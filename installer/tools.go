package main

import (
	"bufio"
	"bytes"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
)

// findTool looks for an Android platform tool: the flag value, the fastboot chosen in the
// settings, platform-tools next to this executable, the ones lvs-installer downloaded, PATH.
func findTool(name, flagValue string) (string, error) {
	if flagValue != "" {
		return flagValue, nil
	}
	if p := loadPrefs().Fastboot; name == "fastboot" && p != "" {
		return p, nil
	}
	exe := exeName(name)
	if self, err := os.Executable(); err == nil {
		for _, dir := range []string{filepath.Dir(self), filepath.Join(filepath.Dir(self), "platform-tools")} {
			p := filepath.Join(dir, exe)
			if st, err := os.Stat(p); err == nil && !st.IsDir() {
				return p, nil
			}
		}
	}
	if p := downloadedTool(name); p != "" {
		return p, nil
	}
	p, err := exec.LookPath(name)
	if err != nil {
		return "", fmt.Errorf("%s not found: run lvs-installer platform-tools (downloads it from Google) or pass --%s",
			name, name)
	}
	return p, nil
}

type Fastboot struct {
	Bin    string
	Serial string
}

func (f Fastboot) args(a ...string) []string {
	if f.Serial != "" {
		return append([]string{"-s", f.Serial}, a...)
	}
	return a
}

// Devices lists the serials of devices in fastboot mode.
func (f Fastboot) Devices() ([]string, error) {
	serials, _, err := f.DevicesDenied()
	return serials, err
}

// DevicesDenied also counts the devices fastboot sees but may not open ("no permissions":
// Linux without a udev rule for the tablet).
func (f Fastboot) DevicesDenied() ([]string, int, error) {
	out, err := exec.Command(f.Bin, "devices").CombinedOutput()
	if err != nil {
		return nil, 0, fmt.Errorf("fastboot devices: %w", err)
	}
	var serials []string
	denied := 0
	sc := bufio.NewScanner(bytes.NewReader(out))
	for sc.Scan() {
		line := sc.Text()
		fields := strings.Fields(line)
		switch {
		case len(fields) >= 2 && fields[1] == "fastboot":
			serials = append(serials, fields[0])
		case strings.Contains(line, "no permissions"):
			denied++
		}
	}
	return serials, denied, nil
}

// Getvar returns a bootloader variable ("" when the bootloader does not know it).
func (f Fastboot) Getvar(name string) (string, error) {
	out, err := exec.Command(f.Bin, f.args("getvar", name)...).CombinedOutput()
	if err != nil {
		return "", fmt.Errorf("fastboot getvar %s: %s", name, strings.TrimSpace(string(out)))
	}
	for _, line := range strings.Split(string(out), "\n") {
		line = strings.TrimSpace(line)
		if v, ok := strings.CutPrefix(line, name+":"); ok {
			return strings.TrimSpace(v), nil
		}
	}
	return "", nil
}

// PartitionSize returns the partition size, or -1 when the bootloader does not report it.
func (f Fastboot) PartitionSize(name string) int64 {
	v, err := f.Getvar("partition-size:" + name)
	if err != nil || v == "" {
		return -1
	}
	n, err := strconv.ParseInt(strings.TrimPrefix(strings.ToLower(v), "0x"), 16, 64)
	if err != nil {
		return -1
	}
	return n
}

// Run executes a fastboot command and shows its output.
func (f Fastboot) Run(a ...string) error {
	cmd := exec.Command(f.Bin, f.args(a...)...)
	cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("fastboot %s: %w", strings.Join(a, " "), err)
	}
	return nil
}

type Adb struct {
	Bin    string
	Serial string
}

func (a Adb) cmd(args ...string) *exec.Cmd {
	if a.Serial != "" {
		args = append([]string{"-s", a.Serial}, args...)
	}
	return exec.Command(a.Bin, args...)
}

// SystemHash reads the SHA-256 of the system partition (needs USB debugging and adb root).
func (a Adb) SystemHash() (string, error) {
	if out, err := a.cmd("wait-for-device").CombinedOutput(); err != nil {
		return "", fmt.Errorf("adb: %s", out)
	}
	_ = a.cmd("root").Run()
	_ = a.cmd("wait-for-device").Run()
	out, err := a.cmd("shell", "sha256sum", "/dev/block/by-name/system").CombinedOutput()
	if err != nil {
		return "", fmt.Errorf("adb shell sha256sum: %s", strings.TrimSpace(string(out)))
	}
	fields := strings.Fields(string(out))
	if len(fields) == 0 || len(fields[0]) != 64 {
		return "", errors.New("unexpected sha256sum output: " + strings.TrimSpace(string(out)))
	}
	return fields[0], nil
}
