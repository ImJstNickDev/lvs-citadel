package main

// Google's Android platform-tools (fastboot, adb). lvs-installer does not ship them: it
// downloads one pinned release from Google, checks its SHA-256 and keeps the few files it
// needs in its data folder. 37.0.1 is the release the TB-8505F was flashed with.

import (
	"archive/zip"
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
)

const ptVersion = "37.0.1"

var ptSHA256 = map[string]string{
	"linux":  "d230f13842f60f782a8645f9c813f8f845bf36089ea7289f28c48f17979313f1",
	"win":    "45f4d63113e895ebde0c90f194099a4676b6ac653bd28d54314a9e022bbc1a99",
	"darwin": "ee39ad5967e95c2a07f04dbcbde96b1a0c916ba376096db5d2f498b7727a5d1d",
}

// the files taken from the archive; the DLLs are what fastboot.exe and adb.exe load
var ptFiles = []string{"fastboot", "adb", "fastboot.exe", "adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll",
	"libwinpthread-1.dll", "NOTICE.txt", "source.properties"}

var ptBaseURL = "https://dl.google.com/android/repository/"

// ptPlatform is Google's name for this system, or "" when there is no build for it.
func ptPlatform() string {
	switch {
	case runtime.GOOS == "linux" && runtime.GOARCH == "amd64":
		return "linux"
	case runtime.GOOS == "windows":
		return "win" // x86-64; Windows on Arm runs it emulated
	case runtime.GOOS == "darwin":
		return "darwin" // universal binaries
	}
	return ""
}

func ptDir() (string, error) {
	d, err := os.UserConfigDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(d, "lvs-installer", "platform-tools", ptVersion), nil
}

func exeName(name string) string {
	if runtime.GOOS == "windows" {
		return name + ".exe"
	}
	return name
}

// downloadedTool is the path of a tool from the downloaded platform-tools, or "".
func downloadedTool(name string) string {
	d, err := ptDir()
	if err != nil {
		return ""
	}
	p := filepath.Join(d, exeName(name))
	if st, err := os.Stat(p); err == nil && !st.IsDir() {
		return p
	}
	return ""
}

// installPlatformTools downloads and unpacks the pinned platform-tools; returns fastboot's path.
func installPlatformTools(ctx context.Context, rep Reporter) (string, error) {
	rep = reporterOr(rep)
	plat := ptPlatform()
	if plat == "" {
		return "", fmt.Errorf("Google has no platform-tools for %s/%s: install fastboot from your system's packages",
			runtime.GOOS, runtime.GOARCH)
	}
	dir, err := ptDir()
	if err != nil {
		return "", err
	}
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return "", err
	}
	name := fmt.Sprintf("platform-tools_r%s-%s.zip", ptVersion, plat)
	rep.Phase("Downloading " + name + " from Google")
	req, err := http.NewRequestWithContext(ctx, "GET", ptBaseURL+name, nil)
	if err != nil {
		return "", err
	}
	resp, err := fileClient.Do(req)
	if err != nil {
		return "", fmt.Errorf("cannot download platform-tools: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return "", fmt.Errorf("cannot download platform-tools: HTTP %d", resp.StatusCode)
	}
	tmp, err := os.CreateTemp(dir, ".download-*.zip")
	if err != nil {
		return "", err
	}
	defer os.Remove(tmp.Name())
	defer tmp.Close()
	pr := &progressReader{r: resp.Body, total: resp.ContentLength, label: "download platform-tools", rep: rep}
	if _, err := io.Copy(tmp, pr); err != nil {
		return "", err
	}
	if err := tmp.Close(); err != nil {
		return "", err
	}
	sum, err := fileSHA256(tmp.Name())
	if err != nil {
		return "", err
	}
	if sum != ptSHA256[plat] {
		return "", errors.New("the downloaded platform-tools do not match the expected SHA-256: nothing was installed")
	}
	if err := unpackPlatformTools(tmp.Name(), dir); err != nil {
		return "", err
	}
	p := downloadedTool("fastboot")
	if p == "" {
		return "", errors.New("fastboot is missing from the platform-tools archive")
	}
	rep.Output(fmt.Sprintf("platform-tools %s installed in %s", ptVersion, dir))
	return p, nil
}

// unpackPlatformTools copies the known files, flat, into dir (nothing else is written).
func unpackPlatformTools(zipPath, dir string) error {
	z, err := zip.OpenReader(zipPath)
	if err != nil {
		return err
	}
	defer z.Close()
	for _, f := range z.File {
		base := filepath.Base(f.Name)
		if f.FileInfo().IsDir() || !strings.HasPrefix(f.Name, "platform-tools/") || !slices.Contains(ptFiles, base) {
			continue
		}
		if err := extractTo(f, filepath.Join(dir, base)); err != nil {
			return err
		}
	}
	return nil
}

func extractTo(f *zip.File, dest string) error {
	r, err := f.Open()
	if err != nil {
		return err
	}
	defer r.Close()
	tmp := dest + ".new"
	w, err := os.OpenFile(tmp, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o755)
	if err != nil {
		return err
	}
	if _, err := io.Copy(w, r); err != nil {
		w.Close()
		os.Remove(tmp)
		return err
	}
	if err := w.Close(); err != nil {
		return err
	}
	return os.Rename(tmp, dest)
}

type progressReader struct {
	r     io.Reader
	done  int64
	total int64
	label string
	rep   Reporter
}

func (p *progressReader) Read(b []byte) (int, error) {
	n, err := p.r.Read(b)
	p.done += int64(n)
	if p.total > 0 {
		p.rep.Progress(p.label, p.done, p.total)
	}
	return n, err
}

func cmdPlatformTools([]string) error {
	p, err := installPlatformTools(context.Background(), nil)
	if err != nil {
		return err
	}
	fmt.Println("fastboot:", p)
	return nil
}
