package main

// Writing a tablet, apart from how it is shown: the command line prints the events, the
// TUI (and later the GUI) draw them.

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"
)

// Reporter receives what happens while downloading, checking and flashing.
type Reporter interface {
	Phase(label string)                       // a new step: "Checking system.img", "Writing system"…
	Progress(label string, done, total int64) // bytes, or chunks for fastboot's sparse parts
	Output(line string)                       // a line from fastboot
}

// cliReporter prints like the command line always did.
type cliReporter struct {
	mu   sync.Mutex
	last time.Time
}

func (r *cliReporter) Phase(label string) { fmt.Printf("\n== %s\n", label) }

func (r *cliReporter) Progress(label string, done, total int64) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if time.Since(r.last) < 500*time.Millisecond && done != total {
		return
	}
	r.last = time.Now()
	pct := 100.0
	if total > 0 {
		pct = float64(done) * 100 / float64(total)
	}
	fmt.Printf("\r  %-28s %5.1f%%", label, pct)
	if done == total {
		fmt.Println()
	}
}

func (r *cliReporter) Output(line string) { fmt.Println(line) }

var cli Reporter = &cliReporter{}

func reporterOr(r Reporter) Reporter {
	if r == nil {
		return cli
	}
	return r
}

// Tablet is a tablet in fastboot mode that passed the checks.
type Tablet struct {
	Serial, Product string
}

// Preflight: exactly one tablet in fastboot mode (or the given serial), the image's product,
// an unlocked bootloader and partitions large enough.
func Preflight(fb *Fastboot, serial string, base *Archive, skip []string) (Tablet, error) {
	serials, err := fb.Devices()
	if err != nil {
		return Tablet{}, err
	}
	if serial == "" {
		if len(serials) != 1 {
			return Tablet{}, fmt.Errorf("found %d devices in fastboot mode: connect exactly one or pass --serial", len(serials))
		}
		fb.Serial = serials[0]
	} else if !slices.Contains(serials, serial) {
		return Tablet{}, fmt.Errorf("device %s is not in fastboot mode", serial)
	} else {
		fb.Serial = serial
	}
	product, err := fb.Getvar("product")
	if err != nil {
		return Tablet{}, err
	}
	if product != base.Manifest.Product {
		return Tablet{}, fmt.Errorf("this tablet is %q, the image is for %q", product, base.Manifest.Product)
	}
	unlocked, err := fb.Getvar("unlocked")
	if err != nil {
		return Tablet{}, err
	}
	if unlocked != "yes" {
		return Tablet{}, errors.New("the bootloader is locked: unlock it first (this erases the tablet)")
	}
	for _, p := range base.Manifest.Partitions {
		if slices.Contains(skip, p.Name) {
			continue
		}
		if size := fb.PartitionSize(p.Name); size >= 0 && size < p.Bytes {
			return Tablet{}, fmt.Errorf("partition %s is %d bytes, image is %d", p.Name, size, p.Bytes)
		}
	}
	return Tablet{Serial: fb.Serial, Product: product}, nil
}

// TabletCheck is what the GUI shows while waiting for the tablet: each check on its own.
type TabletCheck struct {
	Devices    int    `json:"devices"` // in fastboot mode and usable
	Denied     int    `json:"denied"`  // seen but not usable (permissions)
	Serial     string `json:"serial"`
	Product    string `json:"product"`
	ModelOK    bool   `json:"model_ok"`
	UnlockedOK bool   `json:"unlocked_ok"`
	SizesOK    bool   `json:"sizes_ok"`
	Problem    string `json:"problem"` // the first check that failed
	Ready      bool   `json:"ready"`
}

// Inspect runs Preflight's checks and reports them one by one.
func Inspect(fb Fastboot, serial string, base *Archive) TabletCheck {
	var c TabletCheck
	serials, denied, err := fb.DevicesDenied()
	c.Devices, c.Denied = len(serials), denied
	if err != nil {
		c.Problem = err.Error()
		return c
	}
	switch {
	case serial != "" && !slices.Contains(serials, serial):
		return c
	case serial == "" && len(serials) != 1:
		if len(serials) > 1 {
			c.Problem = fmt.Sprintf("%d tablets in fastboot mode: connect only one", len(serials))
		}
		return c
	case serial == "":
		serial = serials[0]
	}
	fb.Serial, c.Serial = serial, serial
	if c.Product, err = fb.Getvar("product"); err != nil {
		c.Problem = err.Error()
		return c
	}
	if c.ModelOK = c.Product == base.Manifest.Product; !c.ModelOK {
		c.Problem = fmt.Sprintf("this tablet is %q, the image is for %q", c.Product, base.Manifest.Product)
		return c
	}
	unlocked, err := fb.Getvar("unlocked")
	if c.UnlockedOK = err == nil && unlocked == "yes"; !c.UnlockedOK {
		c.Problem = "the bootloader is locked: unlock it first (this erases the tablet)"
		return c
	}
	c.SizesOK = true
	for _, p := range base.Manifest.Partitions {
		if size := fb.PartitionSize(p.Name); size >= 0 && size < p.Bytes {
			c.SizesOK = false
			c.Problem = fmt.Sprintf("partition %s is %d bytes, image is %d", p.Name, size, p.Bytes)
			return c
		}
	}
	c.Ready = true
	return c
}

// Steps lists what Write will do, in order: "check", "flash:<partition>", "delta",
// "erase", "reboot" (the GUI draws them before they start).
func Steps(base, dev *Archive, mode string) []string {
	out := []string{"check"}
	for _, p := range base.Manifest.Partitions {
		out = append(out, "flash:"+p.Name)
		if p.Name == "system" && dev != nil {
			out = append(out, "delta")
		}
	}
	if mode == "new" {
		out = append(out, "erase")
	}
	return append(out, "reboot")
}

// stepOf turns a Reporter phase label into its Steps entry ("" for others).
func stepOf(label string, dev *Archive) string {
	switch {
	case label == "Checking the images":
		return "check"
	case strings.HasPrefix(label, "Writing "):
		rest := strings.TrimPrefix(label, "Writing ")
		part, file, _ := strings.Cut(rest, " ← ")
		if dev != nil && file == dev.Manifest.Delta.File {
			return "delta"
		}
		return "flash:" + part
	case strings.HasPrefix(label, "Erasing data"):
		return "erase"
	case label == "Restarting the tablet":
		return "reboot"
	}
	return ""
}

type file struct {
	partition, path string
}

// extract unpacks and checks every image; returns them in flashing order.
func extract(ctx context.Context, base, dev *Archive, dir string, skip []string, rep Reporter) ([]file, error) {
	rep = reporterOr(rep)
	prog := func(label string) func(done, total int64) {
		return func(done, total int64) { rep.Progress(label, done, total) }
	}
	var out []file
	for _, p := range base.Manifest.Partitions {
		if slices.Contains(skip, p.Name) {
			continue
		}
		path, err := base.ExtractContext(ctx, p.File, dir, p.SHA256, p.Bytes, prog("check "+p.File))
		if err != nil {
			return nil, err
		}
		out = append(out, file{p.Name, path})
		if p.Name == "system" && dev != nil {
			d := dev.Manifest.Delta
			path, err := dev.ExtractContext(ctx, d.File, dir, d.SHA256, d.Bytes, prog("check "+d.File))
			if err != nil {
				return nil, err
			}
			out = append(out, file{"system", path})
		}
	}
	return out, nil
}

// Write unpacks and checks the images, flashes them, erases data in "new" mode and reboots.
// Ending ctx stops it: fastboot is killed, and the tablet stays in fastboot mode.
func Write(ctx context.Context, fb Fastboot, base, dev *Archive, mode, workdir string, skip []string, rep Reporter) error {
	rep = reporterOr(rep)
	// next to the base archive by default: /tmp is often in RAM and too small for ~5 GB
	work := workdir
	if work == "" {
		work = filepath.Dir(base.Path)
	}
	dir, err := os.MkdirTemp(work, ".lvs-installer-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dir)
	rep.Phase("Checking the images")
	files, err := extract(ctx, base, dev, dir, skip, rep)
	if errors.Is(err, context.Canceled) {
		return err
	}
	if err != nil {
		return fmt.Errorf("%w (images are unpacked to %s: about 5 GB free needed, see --workdir)", err, work)
	}
	for _, f := range files {
		rep.Phase(fmt.Sprintf("Writing %s ← %s", f.partition, f.path[len(dir)+1:]))
		if err := fb.StreamContext(ctx, rep, f.partition, "-S", "64M", "flash", f.partition, f.path); err != nil {
			if ctx.Err() != nil {
				return ctx.Err()
			}
			return fmt.Errorf("%w\nThe tablet is in an intermediate state: run the same command again", err)
		}
	}
	if mode == "new" {
		rep.Phase("Erasing data (userdata, cache, metadata)")
		if err := fb.StreamContext(ctx, rep, "", "-w"); err != nil {
			return err
		}
	}
	rep.Phase("Restarting the tablet")
	return fb.StreamContext(ctx, rep, "", "reboot")
}

// fastboot prints "Sending sparse 'system' 3/27 (65532 KB)" for every chunk
var sparseRe = regexp.MustCompile(`(?i)(?:sending|writing) sparse '[^']+' (\d+)/(\d+)`)

// Stream runs fastboot, passes its output on line by line and turns chunk counters into progress.
func (f Fastboot) Stream(rep Reporter, label string, a ...string) error {
	return f.StreamContext(context.Background(), rep, label, a...)
}

// StreamContext is Stream that kills fastboot when ctx ends.
func (f Fastboot) StreamContext(ctx context.Context, rep Reporter, label string, a ...string) error {
	cmd := exec.CommandContext(ctx, f.Bin, f.args(a...)...)
	cmd.WaitDelay = 3 * time.Second // once killed, don't wait for children still holding the output
	pr, pw := io.Pipe()
	cmd.Stdout, cmd.Stderr = pw, pw
	if err := cmd.Start(); err != nil {
		return fmt.Errorf("fastboot %s: %w", strings.Join(a, " "), err)
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		sc := bufio.NewScanner(pr)
		sc.Split(scanLinesOrCR)
		for sc.Scan() {
			line := strings.TrimSpace(sc.Text())
			if line == "" {
				continue
			}
			rep.Output(line)
			if m := sparseRe.FindStringSubmatch(line); m != nil && label != "" {
				n, _ := strconv.ParseInt(m[1], 10, 64)
				total, _ := strconv.ParseInt(m[2], 10, 64)
				rep.Progress("write "+label, n-1, total) // chunk n is being sent
			}
		}
	}()
	err := cmd.Wait()
	pw.Close()
	<-done
	if err != nil {
		return fmt.Errorf("fastboot %s: %w", strings.Join(a, " "), err)
	}
	return nil
}

// scanLinesOrCR splits on \n and on \r (fastboot redraws some lines).
func scanLinesOrCR(data []byte, atEOF bool) (int, []byte, error) {
	for i, b := range data {
		if b == '\n' || b == '\r' {
			return i + 1, data[:i], nil
		}
	}
	if atEOF && len(data) > 0 {
		return len(data), data, nil
	}
	return 0, nil, nil
}
