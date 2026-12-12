package main

// doctor: checks that this computer can write a tablet (the same rows as Settings ›
// Diagnostics in the GUI) and, on Linux, installs the udev rule for fastboot.

import (
	"errors"
	"flag"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"time"
)

type cacheInfo struct {
	Entries []cacheEntry `json:"entries"`
	Workdir string       `json:"workdir"`
	Free    int64        `json:"free"`
	Need    int64        `json:"need"`
	Home    string       `json:"home"`
}

func cacheStatus() cacheInfo {
	out := cacheInfo{Entries: listCache(), Workdir: workFolder(""), Need: 5 << 30}
	if out.Entries == nil {
		out.Entries = []cacheEntry{}
	}
	out.Free, _ = freeSpace(out.Workdir)
	out.Home, _ = os.UserHomeDir()
	return out
}

type fastbootInfo struct {
	Path       string `json:"path"`
	Version    string `json:"version"`
	Source     string `json:"source"` // "chosen", "downloaded", "beside", "path", ""
	Downloaded string `json:"downloaded"`
	Error      string `json:"error"`
	Available  bool   `json:"available"` // Google has platform-tools for this system
}

// fastbootStatus: which fastboot would be used (flag = --fastboot, may be "") and its version.
func fastbootStatus(flagPath string) fastbootInfo {
	info := fastbootInfo{Downloaded: downloadedTool("fastboot"), Available: ptPlatform() != ""}
	p, err := findTool("fastboot", flagPath)
	if err != nil {
		info.Error = err.Error()
		return info
	}
	info.Path = p
	switch {
	case p == loadPrefs().Fastboot || p == flagPath:
		info.Source = "chosen"
	case p == info.Downloaded:
		info.Source = "downloaded"
	case strings.HasPrefix(p, filepath.Dir(selfPath())):
		info.Source = "beside"
	default:
		info.Source = "path"
	}
	out, err := exec.Command(p, "--version").CombinedOutput()
	if err != nil {
		info.Error = strings.TrimSpace(string(out))
		if info.Error == "" {
			info.Error = err.Error()
		}
		return info
	}
	first, _, _ := strings.Cut(strings.TrimSpace(string(out)), "\n")
	info.Version = strings.TrimSpace(strings.TrimPrefix(first, "fastboot version"))
	return info
}

func selfPath() string {
	p, _ := os.Executable()
	return p
}

// checkCitadel: is there an LVS Citadel (0.5+) answering at addr, and how fast.
func checkCitadel(addr string) (map[string]any, error) {
	base, err := citadelBase(addr)
	if err != nil {
		return nil, err
	}
	start := time.Now()
	c := &http.Client{Timeout: 6 * time.Second}
	resp, err := c.Get(base + "/api/installer/me")
	if err != nil {
		return nil, fmt.Errorf("cannot reach %s", hostOf(base))
	}
	resp.Body.Close()
	if resp.StatusCode == 404 {
		return nil, fmt.Errorf("%s does not offer installer sign-in: it needs LVS Citadel 0.5 or later", hostOf(base))
	}
	return map[string]any{"url": base, "host": hostOf(base), "ms": time.Since(start).Milliseconds()}, nil
}

func hostOf(u string) string {
	return strings.TrimPrefix(strings.TrimPrefix(u, "https://"), "http://")
}

type diagRow struct {
	ID     string `json:"id"`
	State  string `json:"state"`         // "ok", "warn", "fail"
	Detail string `json:"detail"`        // machine-readable, the page words it
	Fix    string `json:"fix,omitempty"` // "udev": the udev rule would help
}

func diagnostics(flagPath string) []diagRow {
	out := []diagRow{}
	fi := fastbootStatus(flagPath)
	switch {
	case fi.Path == "":
		out = append(out, diagRow{ID: "fastboot", State: "fail", Detail: fi.Error})
	case fi.Error != "":
		out = append(out, diagRow{ID: "fastboot", State: "fail", Detail: fi.Path + ": " + fi.Error})
	default:
		out = append(out, diagRow{ID: "fastboot", State: "ok", Detail: fi.Source + "|" + fi.Version + "|" + fi.Path})
	}
	if fi.Path != "" {
		serials, denied, err := Fastboot{Bin: fi.Path}.DevicesDenied()
		row := diagRow{ID: "usb"}
		switch {
		case err != nil:
			row.State, row.Detail = "fail", err.Error()
		case denied > 0:
			row.State, row.Detail = "fail", "denied"
		case runtime.GOOS == "linux" && len(serials) == 0 && !fastbootAccess():
			row.State, row.Detail = "warn", "unknown"
		default:
			row.State = "ok"
		}
		if runtime.GOOS == "linux" && row.State != "ok" && !udevRuleInstalled() {
			// even with a rule elsewhere, a denied tablet may be a vendor that rule misses
			row.Fix = "udev"
		}
		out = append(out, row)
		state := "warn"
		if len(serials) > 0 {
			state = "ok"
		}
		out = append(out, diagRow{ID: "tablet", State: state, Detail: strings.Join(serials, ", ")})
	}
	ci := cacheStatus()
	state := "ok"
	if ci.Free < ci.Need {
		state = "fail"
	}
	out = append(out, diagRow{ID: "space", State: state, Detail: fmt.Sprintf("%d|%s", ci.Free, ci.Workdir)})
	if s := loadSession(); s != nil {
		if r, err := checkCitadel(s.URL); err != nil {
			out = append(out, diagRow{ID: "citadel", State: "fail", Detail: err.Error()})
		} else {
			out = append(out, diagRow{ID: "citadel", State: "ok", Detail: fmt.Sprintf("%s|%v", r["host"], r["ms"])})
		}
	}
	return out
}

// ---------------------------------------------------------------- udev (Linux)

const udevRulePath = "/etc/udev/rules.d/51-lvs-installer.rules"

// Any USB device offering the fastboot interface (class ff, subclass 42, protocol 03),
// whatever its vendor: the logged-in user gets access (uaccess), nobody else.
const udevRule = `# Installed by lvs-installer doctor: lets the logged-in user use tablets in fastboot mode
# without being administrator. Remove: sudo rm ` + udevRulePath + ` && sudo udevadm control --reload
SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ENV{ID_USB_INTERFACES}=="*:ff4203:*", TAG+="uaccess"
`

func udevRuleInstalled() bool {
	b, err := os.ReadFile(udevRulePath)
	return err == nil && string(b) == udevRule
}

// fastbootAccess: does some udev rule already give users fastboot devices? Ours, systemd's own
// (70-uaccess.rules has the fastboot interface since systemd 258) or the android-udev package.
func fastbootAccess() bool {
	if udevRuleInstalled() {
		return true
	}
	for _, dir := range []string{"/etc/udev/rules.d", "/usr/lib/udev/rules.d", "/lib/udev/rules.d"} {
		files, _ := filepath.Glob(filepath.Join(dir, "*.rules"))
		for _, f := range files {
			if strings.HasSuffix(f, "/51-android.rules") {
				return true
			}
			if b, err := os.ReadFile(f); err == nil && strings.Contains(string(b), "ff4203") &&
				strings.Contains(string(b), "uaccess") {
				return true
			}
		}
	}
	return false
}

// writeUdevRule writes the rule to path and, when reload is set, tells udev about it.
func writeUdevRule(path string, reload bool) error {
	if err := os.WriteFile(path, []byte(udevRule), 0o644); err != nil {
		return err
	}
	if !reload {
		return nil
	}
	if out, err := exec.Command("udevadm", "control", "--reload-rules").CombinedOutput(); err != nil {
		return fmt.Errorf("udevadm control: %s", strings.TrimSpace(string(out)))
	}
	// devices already plugged in get the new permissions too
	exec.Command("udevadm", "trigger", "--subsystem-match=usb", "--action=change").Run()
	return nil
}

// installUdevRuleAsAdmin: for the GUI, which never runs as root: polkit asks for the password
// and runs only "lvs-installer doctor --install-udev".
func installUdevRuleAsAdmin() error {
	if runtime.GOOS != "linux" {
		return errors.New("the udev rule is only needed on Linux")
	}
	pk, err := exec.LookPath("pkexec")
	if err != nil {
		return errors.New("pkexec is missing: in a terminal run  sudo " + selfPath() + " doctor --install-udev")
	}
	out, err := exec.Command(pk, selfPath(), "doctor", "--install-udev").CombinedOutput()
	if err != nil {
		msg := strings.TrimSpace(string(out))
		if code, ok := err.(*exec.ExitError); ok && (code.ExitCode() == 126 || code.ExitCode() == 127) && msg == "" {
			msg = "the administrator password was not given"
		}
		if msg == "" {
			msg = err.Error()
		}
		return errors.New(msg)
	}
	return nil
}

func cmdDoctor(args []string) error {
	fs := flag.NewFlagSet("doctor", flag.ExitOnError)
	install := fs.Bool("install-udev", false, "install the udev rule for fastboot (Linux, as root)")
	fb := fs.String("fastboot", "", "fastboot to check (default: as when writing)")
	fs.Parse(args)
	if *install {
		if runtime.GOOS != "linux" {
			return errors.New("the udev rule is only needed on Linux")
		}
		if os.Geteuid() != 0 {
			return errors.New("installing the udev rule needs root: sudo " + selfPath() + " doctor --install-udev")
		}
		if err := writeUdevRule(udevRulePath, true); err != nil {
			return err
		}
		fmt.Println("Installed", udevRulePath+". Unplug the tablet and plug it in again.")
		return nil
	}
	mark := map[string]string{"ok": "ok  ", "warn": "??  ", "fail": "FAIL"}
	bad := false
	for _, r := range diagnostics(*fb) {
		fmt.Printf("%s  %-9s %s\n", mark[r.State], r.ID, doctorText(r))
		if r.Fix == "udev" {
			fmt.Printf("                 fix: sudo %s doctor --install-udev\n", selfPath())
		}
		bad = bad || r.State == "fail"
	}
	if bad {
		return errors.New("some checks failed")
	}
	return nil
}

func doctorText(r diagRow) string {
	switch r.ID {
	case "fastboot":
		if r.State == "ok" {
			p := strings.SplitN(r.Detail, "|", 3)
			return fmt.Sprintf("%s (%s, %s)", p[2], p[1], p[0])
		}
	case "usb":
		switch r.Detail {
		case "":
			return "the tablet can be used"
		case "denied":
			return "a tablet is connected but this user may not use it"
		case "unknown":
			return "no udev rule for fastboot: tablets may need root"
		}
	case "tablet":
		if r.Detail == "" {
			return "none in fastboot mode right now"
		}
	case "space":
		p := strings.SplitN(r.Detail, "|", 2)
		n, _ := strconv.ParseInt(p[0], 10, 64)
		return fmt.Sprintf("%.1f GB free in %s (about 5 GB needed)", float64(n)/(1<<30), p[1])
	case "citadel":
		if r.State == "ok" {
			p := strings.SplitN(r.Detail, "|", 2)
			return fmt.Sprintf("%s answers in %s ms", p[0], p[1])
		}
	}
	return r.Detail
}
