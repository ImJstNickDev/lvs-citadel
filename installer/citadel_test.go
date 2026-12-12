package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// fakeCitadel answers the installer API: the link is approved at the second poll.
func fakeCitadel(t *testing.T, archive []byte) (*httptest.Server, *atomic.Int32) {
	var polls atomic.Int32
	mux := http.NewServeMux()
	mux.HandleFunc("POST /api/installer/link", func(w http.ResponseWriter, r *http.Request) {
		json.NewEncoder(w).Encode(map[string]any{"user_code": "ABCD-EFGH", "device_code": "dc", "interval": 1,
			"expires_in": 60, "verification_uri": "http://x/connect", "verification_uri_complete": "http://x/connect?code=ABCD-EFGH"})
	})
	mux.HandleFunc("POST /api/installer/token", func(w http.ResponseWriter, r *http.Request) {
		if polls.Add(1) < 2 {
			w.WriteHeader(428)
			w.Write([]byte(`{"error":"pending"}`))
			return
		}
		w.Write([]byte(`{"token":"lvi_t","user":"owner","instance":"Test","expires_at":4102444800}`))
	})
	mux.HandleFunc("GET /api/installer/images", func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer lvi_t" {
			w.WriteHeader(401)
			return
		}
		img := map[string]any{"id": 7, "release": "R1", "bytes": len(archive), "sha256": hexsum(archive), "file": "base/base-R1-7.lvsimg"}
		json.NewEncoder(w).Encode(map[string]any{"licenses": []any{map[string]any{"license": "0001", "label": "Aula",
			"image": map[string]any{"id": 8, "release": "R1", "bytes": len(archive), "sha256": hexsum(archive),
				"file": "licenses/0001/0001-8.lvsimg"}, "base": img}}})
	})
	mux.HandleFunc("GET /api/installer/builds/{id}", func(w http.ResponseWriter, r *http.Request) {
		http.ServeContent(w, r, "a.lvsimg", time.Time{}, strings.NewReader(string(archive)))
	})
	srv := httptest.NewServer(mux)
	t.Cleanup(srv.Close)
	return srv, &polls
}

func isolate(t *testing.T) string {
	d := t.TempDir()
	t.Setenv("XDG_CONFIG_HOME", filepath.Join(d, "config"))
	t.Setenv("XDG_CACHE_HOME", filepath.Join(d, "cache"))
	t.Setenv("HOME", d)
	t.Setenv("AppData", filepath.Join(d, "config"))
	t.Setenv("LocalAppData", filepath.Join(d, "cache"))
	pollInterval = func(*link) time.Duration { return 10 * time.Millisecond }
	return d
}

func TestSignInDownloadResume(t *testing.T) {
	isolate(t)
	archive := []byte(strings.Repeat("0123456789", 50000))
	srv, polls := fakeCitadel(t, archive)
	s, err := signIn(srv.URL)
	if err != nil {
		t.Fatal(err)
	}
	if s.Token != "lvi_t" || polls.Load() != 2 {
		t.Fatalf("sign-in: %+v after %d polls", s, polls.Load())
	}
	if got := loadSession(); got == nil || got.URL != srv.URL {
		t.Fatalf("session not saved: %+v", got)
	}
	p, _ := configFile()
	if st, _ := os.Stat(p); st.Mode().Perm() != 0o600 {
		t.Fatalf("session file mode %v", st.Mode().Perm())
	}

	// a partial download resumes; a complete one is not fetched again
	dir := t.TempDir()
	os.WriteFile(filepath.Join(dir, "base-R1-7.lvsimg.part"), archive[:123456], 0o644)
	lic, err := s.find("0001")
	if err != nil {
		t.Fatal(err)
	}
	path, err := s.download(*lic.Base, dir, "base", nil)
	if err != nil {
		t.Fatal(err)
	}
	if got, _ := os.ReadFile(path); string(got) != string(archive) {
		t.Fatal("resumed download differs")
	}
	if _, err := s.download(*lic.Base, dir, "base", nil); err != nil {
		t.Fatal(err)
	}

	// a damaged partial file is caught by the checksum and removed; the next try starts over
	os.WriteFile(filepath.Join(dir, "0001-8.lvsimg.part"), []byte("XXXX"), 0o644)
	if _, err := s.download(lic.Image, dir, "image", nil); err == nil || !strings.Contains(err.Error(), "damaged") {
		t.Fatalf("expected a damaged download, got %v", err)
	}
	if _, err := s.download(lic.Image, dir, "image", nil); err != nil {
		t.Fatal(err)
	}
	if _, err := s.find("0002"); err == nil {
		t.Fatal("unknown license accepted")
	}
}

func TestCitadelBase(t *testing.T) {
	for in, want := range map[string]string{
		"citadel.example.com":           "https://citadel.example.com",
		"https://citadel.example.com/x": "https://citadel.example.com",
		"http://127.0.0.1:18080":        "http://127.0.0.1:18080",
		"localhost:8000":                "http://localhost:8000",
	} {
		if got, err := citadelBase(in); err != nil || got != want {
			t.Errorf("%s: %q %v", in, got, err)
		}
	}
	if _, err := citadelBase("http://citadel.example.com"); err == nil {
		t.Error("plain HTTP accepted for a public host")
	}
}

func TestPickImages(t *testing.T) {
	isolate(t)
	fx := newFixture(t)
	wd, _ := os.Getwd()
	defer os.Chdir(wd)
	os.Chdir(fx.dir)

	c := &common{}
	if err := pickImages(c, true); err != nil {
		t.Fatal(err)
	}
	if c.base != fx.base || c.device != fx.dev {
		t.Fatalf("picked %q %q", c.base, c.device)
	}
	if err := pickImages(&common{license: "2"}, true); err == nil {
		t.Fatal("license 0002 has no image here")
	}

	// two licenses: the installer asks which one
	other := filepath.Join(fx.dir, "0002-3.lvsimg")
	writeArchive(t, other, fx.key, map[string]any{"t": "lvsimg", "v": 1, "kind": "license", "license": "0002",
		"build": 3, "release": "R1", "product": "akita_row_wifi",
		"base":          map[string]any{"partition": "system", "sha256": hexsum(fx.system), "bytes": len(fx.system)},
		"delta":         map[string]any{"file": "system.delta.simg", "bytes": len(fx.delta), "sha256": hexsum(fx.delta)},
		"system_sha256": strings.Repeat("a", 64)},
		map[string][]byte{"system.delta.simg": fx.delta})
	if err := pickImages(&common{}, true); err == nil || !strings.Contains(err.Error(), "--license") {
		t.Fatalf("expected a choice, got %v", err)
	}
	c = &common{license: "2"}
	if err := pickImages(c, true); err != nil || c.device != other || c.base != fx.base {
		t.Fatalf("license 2: %q %q %v", c.base, c.device, err)
	}
}
