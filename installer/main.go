// lvs-installer flashes an LVS OS image (.lvsimg archives from LVS Citadel) onto a tablet.
//
//	lvs-installer login CITADEL          (then: images, download --license N, logout)
//	lvs-installer check  [--license N | --base base-R.lvsimg [--device NNNN-B.lvsimg]]
//	lvs-installer flash  [--license N | --base … --device …] [--mode update|new]
//	lvs-installer verify [--license N | --device NNNN-B.lvsimg]
//	lvs-installer adb-tunnel --citadel URL --token T
//
// Without paths the images are looked for in the current folder, next to the program and in
// the download cache.
package main

import (
	"bufio"
	"errors"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"
)

var version = "0.5.0"

func main() {
	if len(os.Args) < 2 {
		usage()
		os.Exit(2)
	}
	var err error
	switch os.Args[1] {
	case "check":
		err = cmdCheck(os.Args[2:])
	case "flash":
		err = cmdFlash(os.Args[2:])
	case "verify":
		err = cmdVerify(os.Args[2:])
	case "adb-tunnel":
		err = cmdTunnel(os.Args[2:])
	case "login":
		err = cmdLogin(os.Args[2:])
	case "logout":
		err = cmdLogout(os.Args[2:])
	case "images":
		err = cmdImages(os.Args[2:])
	case "download":
		err = cmdDownload(os.Args[2:])
	case "version", "--version":
		fmt.Println("lvs-installer", version)
	default:
		usage()
		os.Exit(2)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "\nERROR:", err)
		os.Exit(1)
	}
}

func usage() {
	fmt.Fprint(os.Stderr, `lvs-installer `+version+` — flash LVS OS images from LVS Citadel

  lvs-installer login CITADEL-ADDRESS
      sign in with a code: open CITADEL-ADDRESS/connect, enter the code shown here.
      The sign-in can only list and download images; it lasts 30 days.
  lvs-installer images                  the images on Citadel, one per license
  lvs-installer download --license N    download a license's image and base archive (cached)
  lvs-installer logout

  Images: without --base/--device the installer uses the .lvsimg files in the current
  folder, next to the program and in the download cache; --license N picks one license
  (and, when signed in, downloads its newest image if it is not here yet).

  lvs-installer check  [--license N | --base BASE.lvsimg [--device DEVICE.lvsimg]]
      verify the archives (signature, pairing, every file's SHA-256); touches no device

  lvs-installer flash  [--license N | --base BASE.lvsimg [--device DEVICE.lvsimg]] [--mode update|new]
      tablet in fastboot mode, bootloader unlocked. Flashes every partition of the base
      archive, then the device delta onto system.
      --mode update  (default) keeps the tablet's data and apps
      --mode new     also ERASES all data (userdata, cache, metadata): first install

  lvs-installer verify [--license N | --device DEVICE.lvsimg]
      after boot, with USB debugging on: compares the system partition with the image

  lvs-installer adb-tunnel --citadel https://… --token lvt_… [--listen 127.0.0.1:15555]
      adb to a tablet through Citadel (tablet in maintenance with wireless debugging; token
      from the license page, Terminal tab). Then: adb connect 127.0.0.1:15555
      --scrcpy   also connect adb and open the screen with scrcpy, view only
      --control  with --scrcpy: mouse and keyboard reach the tablet

Common options: --serial S, --fastboot PATH, --adb PATH
Flash only:     --skip p1,p2, --workdir DIR (unpacked images, ~5 GB; default: next to --base),
                --allow-local-url (a closed image pointing at a Citadel on localhost: refused otherwise)
`)
}

type common struct {
	base, device, license, serial, fastboot, adb, mode, skip, workdir string
	yes, allowLocal                                                   bool
}

func parse(name string, args []string) (*common, error) {
	c := &common{}
	fs := flag.NewFlagSet(name, flag.ContinueOnError)
	fs.StringVar(&c.base, "base", "", "base .lvsimg archive")
	fs.StringVar(&c.device, "device", "", "device .lvsimg archive")
	fs.StringVar(&c.license, "license", "", "license number: pick (or download) its image")
	fs.StringVar(&c.serial, "serial", "", "device serial (when several are connected)")
	fs.StringVar(&c.fastboot, "fastboot", "", "path to fastboot")
	fs.StringVar(&c.adb, "adb", "", "path to adb")
	fs.StringVar(&c.mode, "mode", "update", "update (keep data) or new (erase data)")
	fs.StringVar(&c.skip, "skip", "", "comma-separated partitions not to flash")
	fs.StringVar(&c.workdir, "workdir", "", "folder for the unpacked images (default: the base archive's folder)")
	fs.BoolVar(&c.yes, "yes", false, "do not ask before flashing in update mode")
	fs.BoolVar(&c.allowLocal, "allow-local-url", false, "flash even if a closed image points at a Citadel on localhost")
	if err := fs.Parse(args); err != nil {
		return nil, err
	}
	if fs.NArg() > 0 {
		return nil, fmt.Errorf("unexpected argument %q", fs.Arg(0))
	}
	return c, nil
}

func openPair(c *common) (*Archive, *Archive, error) {
	if c.base == "" {
		if err := pickImages(c, true); err != nil {
			return nil, nil, err
		}
	}
	base, err := OpenArchive(c.base)
	if err != nil {
		return nil, nil, err
	}
	var dev *Archive
	if c.device != "" {
		if dev, err = OpenArchive(c.device); err != nil {
			base.Close()
			return nil, nil, err
		}
	}
	if err := Pair(base, dev); err != nil {
		base.Close()
		if dev != nil {
			dev.Close()
		}
		return nil, nil, err
	}
	return base, dev, nil
}

func describe(base, dev *Archive) {
	m := base.Manifest
	fmt.Printf("OS release   %s  (%s, %s)\n", m.Release, m.Device, m.Product)
	fmt.Printf("Instance     %s…\n", base.Fingerprint[:16])
	names := []string{}
	for _, p := range m.Partitions {
		names = append(names, p.Name)
	}
	fmt.Printf("Partitions   %s\n", strings.Join(names, ", "))
	if dev != nil {
		d := dev.Manifest
		apps := []string{}
		for _, a := range d.Apps {
			apps = append(apps, a.Package)
		}
		fmt.Printf("Device       license %s, image %d, Sentinel %s\n", d.License, d.Build, d.Sentinel)
		if len(apps) > 0 {
			fmt.Printf("Apps         %s\n", strings.Join(apps, ", "))
		}
		fmt.Printf("system hash  %s\n", d.SystemSHA256)
		switch {
		case d.CitadelURL == "" && d.Variant == "":
			fmt.Println("Citadel      (not recorded: image built before Citadel 0.5)")
		case d.Variant == "dev":
			fmt.Printf("Citadel      %s  (development release: USB debugging open)\n", d.CitadelURL)
		default:
			fmt.Printf("Citadel      %s\n", d.CitadelURL)
		}
		if w := UnreachableCitadel(d); w != "" {
			fmt.Printf("\nWARNING      %s.\n", w)
		}
	}
}

func progress(label string) func(done, total int64) {
	last := time.Time{}
	return func(done, total int64) {
		if time.Since(last) < 500*time.Millisecond && done != total {
			return
		}
		last = time.Now()
		pct := 100.0
		if total > 0 {
			pct = float64(done) * 100 / float64(total)
		}
		fmt.Printf("\r  %-28s %5.1f%%", label, pct)
		if done == total {
			fmt.Println()
		}
	}
}

type file struct {
	partition, path string
}

// extract unpacks and checks every image; returns them in flashing order.
func extract(base, dev *Archive, dir string, skip []string) ([]file, error) {
	var out []file
	for _, p := range base.Manifest.Partitions {
		if slices.Contains(skip, p.Name) {
			continue
		}
		path, err := base.Extract(p.File, dir, p.SHA256, p.Bytes, progress("check "+p.File))
		if err != nil {
			return nil, err
		}
		out = append(out, file{p.Name, path})
		if p.Name == "system" && dev != nil {
			d := dev.Manifest.Delta
			path, err := dev.Extract(d.File, dir, d.SHA256, d.Bytes, progress("check "+d.File))
			if err != nil {
				return nil, err
			}
			out = append(out, file{"system", path})
		}
	}
	return out, nil
}

func cmdCheck(args []string) error {
	c, err := parse("check", args)
	if err != nil {
		return err
	}
	base, dev, err := openPair(c)
	if err != nil {
		return err
	}
	defer base.Close()
	if dev != nil {
		defer dev.Close()
	}
	describe(base, dev)
	if _, err := extract(base, dev, "", nil); err != nil {
		return err
	}
	fmt.Println("\nOK: signatures, pairing and every file's SHA-256 are valid.")
	return nil
}

func ask(prompt string) string {
	fmt.Print(prompt)
	line, _ := bufio.NewReader(os.Stdin).ReadString('\n')
	return strings.TrimSpace(line)
}

func cmdFlash(args []string) error {
	c, err := parse("flash", args)
	if err != nil {
		return err
	}
	if c.mode != "update" && c.mode != "new" {
		return errors.New("--mode must be update or new")
	}
	skip := []string{}
	if c.skip != "" {
		skip = strings.Split(c.skip, ",")
	}
	if slices.Contains(skip, "system") {
		return errors.New("system cannot be skipped")
	}
	base, dev, err := openPair(c)
	if err != nil {
		return err
	}
	defer base.Close()
	if dev != nil {
		defer dev.Close()
	}
	if dev != nil && !c.allowLocal {
		if w := UnreachableCitadel(dev.Manifest); w != "" {
			return errors.New(w + " (--allow-local-url to flash it anyway)")
		}
	}
	bin, err := findTool("fastboot", c.fastboot)
	if err != nil {
		return err
	}
	fb := Fastboot{Bin: bin, Serial: c.serial}

	// device pre-flight: exactly one tablet, the right product, unlocked, partitions large enough
	serials, err := fb.Devices()
	if err != nil {
		return err
	}
	if c.serial == "" {
		if len(serials) != 1 {
			return fmt.Errorf("found %d devices in fastboot mode: connect exactly one or pass --serial", len(serials))
		}
		fb.Serial = serials[0]
	} else if !slices.Contains(serials, c.serial) {
		return fmt.Errorf("device %s is not in fastboot mode", c.serial)
	}
	product, err := fb.Getvar("product")
	if err != nil {
		return err
	}
	if product != base.Manifest.Product {
		return fmt.Errorf("this tablet is %q, the image is for %q", product, base.Manifest.Product)
	}
	unlocked, err := fb.Getvar("unlocked")
	if err != nil {
		return err
	}
	if unlocked != "yes" {
		return errors.New("the bootloader is locked: unlock it first (this erases the tablet)")
	}
	for _, p := range base.Manifest.Partitions {
		if slices.Contains(skip, p.Name) {
			continue
		}
		if size := fb.PartitionSize(p.Name); size >= 0 && size < p.Bytes {
			return fmt.Errorf("partition %s is %d bytes, image is %d", p.Name, size, p.Bytes)
		}
	}

	fmt.Printf("Tablet       %s (%s, bootloader unlocked)\n", fb.Serial, product)
	describe(base, dev)
	if len(skip) > 0 {
		fmt.Printf("Skipped      %s\n", strings.Join(skip, ", "))
	}
	if c.mode == "new" {
		fmt.Println("\nMode         NEW INSTALL — every app, setting and file on the tablet will be ERASED.")
		if ask(fmt.Sprintf("Type ERASE %s to continue: ", fb.Serial)) != "ERASE "+fb.Serial {
			return errors.New("cancelled")
		}
	} else {
		fmt.Println("\nMode         update — data and apps on the tablet are kept")
		if !c.yes && !strings.EqualFold(ask("Flash now? [y/N] "), "y") {
			return errors.New("cancelled")
		}
	}

	// next to the base archive by default: /tmp is often in RAM and too small for ~5 GB
	work := c.workdir
	if work == "" {
		work = filepath.Dir(c.base)
	}
	dir, err := os.MkdirTemp(work, ".lvs-installer-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dir)
	files, err := extract(base, dev, dir, skip)
	if err != nil {
		return fmt.Errorf("%w (images are unpacked to %s: about 5 GB free needed, see --workdir)", err, work)
	}
	start := time.Now()
	for _, f := range files {
		fmt.Printf("\n== %s ← %s\n", f.partition, f.path[len(dir)+1:])
		if err := fb.Run("-S", "64M", "flash", f.partition, f.path); err != nil {
			return fmt.Errorf("%w\nThe tablet is in an intermediate state: run the same command again", err)
		}
	}
	if c.mode == "new" {
		fmt.Println("\n== erasing data (userdata, cache, metadata)")
		if err := fb.Run("-w"); err != nil {
			return err
		}
	}
	if err := fb.Run("reboot"); err != nil {
		return err
	}
	fmt.Printf("\nDone in %s. The tablet is restarting.\n", time.Since(start).Round(time.Second))
	if dev != nil {
		fmt.Printf("To verify the system partition later (USB debugging on):\n  lvs-installer verify --device %s\n", c.device)
	}
	return nil
}

func cmdVerify(args []string) error {
	c, err := parse("verify", args)
	if err != nil {
		return err
	}
	if c.device == "" {
		if err := pickImages(c, false); err != nil {
			return err
		}
	}
	dev, err := OpenArchive(c.device)
	if err != nil {
		return err
	}
	defer dev.Close()
	if dev.Manifest.Kind != "license" {
		return errors.New("--device must be a device archive")
	}
	bin, err := findTool("adb", c.adb)
	if err != nil {
		return err
	}
	fmt.Println("Waiting for the tablet (USB debugging)…")
	got, err := Adb{Bin: bin, Serial: c.serial}.SystemHash()
	if err != nil {
		return err
	}
	if got != dev.Manifest.SystemSHA256 {
		return fmt.Errorf("system partition differs from license %s image %d:\n  tablet %s\n  image  %s",
			dev.Manifest.License, dev.Manifest.Build, got, dev.Manifest.SystemSHA256)
	}
	fmt.Printf("OK: system partition matches license %s image %d.\n", dev.Manifest.License, dev.Manifest.Build)
	return nil
}
