package main

import (
	"archive/zip"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

func TestPlatformToolsDownload(t *testing.T) {
	isolate(t)
	plat := ptPlatform()
	if plat == "" {
		t.Skip("no platform-tools for this system")
	}
	var zipped bytes.Buffer
	z := zip.NewWriter(&zipped)
	for name, body := range map[string]string{"platform-tools/" + exeName("fastboot"): "fb",
		"platform-tools/" + exeName("adb"): "adb", "platform-tools/systrace/evil": "no", "../escape": "no"} {
		w, _ := z.Create(name)
		w.Write([]byte(body))
	}
	z.Close()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.Write(zipped.Bytes()) }))
	defer srv.Close()
	oldURL, oldSum := ptBaseURL, ptSHA256[plat]
	defer func() { ptBaseURL, ptSHA256[plat] = oldURL, oldSum }()
	ptBaseURL = srv.URL + "/"

	ptSHA256[plat] = strings.Repeat("0", 64)
	if _, err := installPlatformTools(context.Background(), &recorder{}); err == nil || downloadedTool("fastboot") != "" {
		t.Fatal("an archive with the wrong SHA-256 was installed")
	}
	ptSHA256[plat] = hexsum(zipped.Bytes())
	p, err := installPlatformTools(context.Background(), &recorder{})
	if err != nil {
		t.Fatal(err)
	}
	if got, _ := os.ReadFile(p); string(got) != "fb" || downloadedTool("adb") == "" {
		t.Fatalf("fastboot at %s: %q", p, got)
	}
	entries, _ := os.ReadDir(filepath.Dir(p))
	if len(entries) != 2 {
		t.Fatalf("only fastboot and adb belong there, found %d files", len(entries))
	}
	if got, _ := findTool("fastboot", ""); got != p && !nextToTest("fastboot") {
		t.Fatalf("findTool: %s", got)
	}
	savePrefs(prefs{Fastboot: "/opt/my/fastboot"})
	if got, _ := findTool("fastboot", ""); got != "/opt/my/fastboot" {
		t.Fatalf("the chosen fastboot comes first, got %s", got)
	}
}

func nextToTest(name string) bool {
	self, _ := os.Executable()
	_, err := os.Stat(filepath.Join(filepath.Dir(self), exeName(name)))
	return err == nil
}

func TestHistory(t *testing.T) {
	isolate(t)
	r := newRecord("HGT/../X", "0001", 23, "new")
	r.add("Sending sparse 'system' 1/2")
	if err := r.finish(errors.New("FAILED (no link)"), false); err != nil {
		t.Fatal(err)
	}
	if strings.ContainsAny(r.ID, "/.") {
		t.Fatalf("record id %q", r.ID)
	}
	list := listHistory()
	if len(list) != 1 || list[0].Result != "failed" || list[0].Log != nil {
		t.Fatalf("list %+v", list)
	}
	full, err := loadRecord(r.ID)
	if err != nil || len(full.Log) != 1 || full.Error != "FAILED (no link)" {
		t.Fatalf("load %+v %v", full, err)
	}
	if _, err := loadRecord("../citadel"); err == nil {
		t.Fatal("a path was accepted as a record id")
	}
}

func TestCacheListAndRemove(t *testing.T) {
	isolate(t)
	root, _ := cacheRoot()
	host := filepath.Join(root, "citadel.example.org")
	os.MkdirAll(host, 0o755)
	fx := newFixture(t)
	for _, f := range []string{fx.base, fx.dev} {
		raw, _ := os.ReadFile(f)
		os.WriteFile(filepath.Join(host, filepath.Base(f)), raw, 0o644)
	}
	os.WriteFile(filepath.Join(host, "0001-9.lvsimg.part"), []byte("partial"), 0o644)
	os.MkdirAll(filepath.Join(host, ".lvs-installer-123"), 0o755)
	os.WriteFile(filepath.Join(host, ".lvs-installer-123", "system.img"), []byte("unpacked"), 0o644)
	os.WriteFile(filepath.Join(host, "notes.txt"), []byte("mine"), 0o644)

	kinds := map[string]cacheEntry{}
	for _, e := range listCache() {
		kinds[e.Kind] = e
	}
	if len(kinds) != 4 || kinds["base"].Unused || kinds["license"].Unused || !kinds["partial"].Unused ||
		kinds["work"].Bytes != 8 {
		t.Fatalf("cache %+v", kinds)
	}
	if _, err := removeCached([]string{filepath.Join(host, "notes.txt")}); err == nil {
		t.Fatal("a file that is not the installer's was removed")
	}
	if _, err := removeCached([]string{fx.base}); err == nil {
		t.Fatal("an archive outside the cache was removed")
	}
	freed, err := removeCached([]string{kinds["partial"].Path, kinds["work"].Path})
	if err != nil || freed != 15 {
		t.Fatalf("freed %d %v", freed, err)
	}
	if _, err := os.Stat(filepath.Join(host, "notes.txt")); err != nil {
		t.Fatal("notes.txt is gone")
	}
	if n, err := freeSpace(filepath.Join(host, "not", "yet")); err != nil || n <= 0 {
		t.Fatalf("free space %d %v", n, err)
	}
}

func TestActivation(t *testing.T) {
	isolate(t)
	renewed := false
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer lvi_t" || r.URL.Path != "/api/installer/licenses/0001/activation" {
			w.WriteHeader(404)
			return
		}
		a := activation{License: "0001", Activated: true}
		if r.Method == "POST" {
			renewed = true
			a.Code, a.QRText = "K7QP 3XMD 9WTA", "LVS1:0001:K7QP3XMD9WTA"
		}
		json.NewEncoder(w).Encode(a)
	}))
	defer srv.Close()
	s := &session{URL: srv.URL, Token: "lvi_t"}
	a, err := s.activation("0001", false)
	if err != nil || !a.Activated || a.Code != "" {
		t.Fatalf("%+v %v", a, err)
	}
	if a, err = s.activation("0001", true); err != nil || !renewed || a.Code == "" {
		t.Fatalf("renew %+v %v", a, err)
	}
	if _, err := s.activation("0002", false); err == nil {
		t.Fatal("an unknown license gave a code")
	}
}

func TestWriteStops(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("a shell script stands in for fastboot")
	}
	fx := newFixture(t)
	slow := filepath.Join(t.TempDir(), "fastboot")
	os.WriteFile(slow, []byte("#!/bin/sh\necho \"Sending sparse 'system' 1/9\"\nsleep 30\n"), 0o755)
	base, _ := OpenArchive(fx.base)
	defer base.Close()
	ctx, cancel := context.WithCancel(context.Background())
	time.AfterFunc(300*time.Millisecond, cancel)
	start := time.Now()
	err := Write(ctx, Fastboot{Bin: slow}, base, nil, "update", t.TempDir(), nil, &recorder{})
	if !errors.Is(err, context.Canceled) || time.Since(start) > 10*time.Second {
		t.Fatalf("write was not stopped: %v after %s", err, time.Since(start))
	}
}

func TestUdevRuleAndDoctorText(t *testing.T) {
	p := filepath.Join(t.TempDir(), "51-lvs-installer.rules")
	if err := writeUdevRule(p, false); err != nil {
		t.Fatal(err)
	}
	b, _ := os.ReadFile(p)
	if !strings.Contains(string(b), `ENV{ID_USB_INTERFACES}=="*:ff4203:*", TAG+="uaccess"`) || strings.Contains(string(b), "MODE=") {
		t.Fatalf("rule: %s", b)
	}
	for _, c := range []struct {
		r    diagRow
		want string
	}{
		{diagRow{ID: "fastboot", State: "ok", Detail: "downloaded|37.0.1|/x/fastboot"}, "/x/fastboot (37.0.1, downloaded)"},
		{diagRow{ID: "usb", State: "fail", Detail: "denied"}, "may not use it"},
		{diagRow{ID: "space", State: "ok", Detail: "6442450944|/w"}, "6.0 GB free in /w"},
		{diagRow{ID: "citadel", State: "ok", Detail: "c.example|42"}, "c.example answers in 42 ms"},
	} {
		if got := doctorText(c.r); !strings.Contains(got, c.want) {
			t.Errorf("%s: %q, want %q", c.r.ID, got, c.want)
		}
	}
}
