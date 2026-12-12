package main

import (
	"archive/zip"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func hexsum(b []byte) string { s := sha256.Sum256(b); return hex.EncodeToString(s[:]) }

func writeArchive(t *testing.T, path string, key *ecdsa.PrivateKey, payload map[string]any, files map[string][]byte) {
	t.Helper()
	spki, _ := x509.MarshalPKIXPublicKey(&key.PublicKey)
	fp := sha256.Sum256(spki)
	if _, ok := payload["instance"]; !ok {
		payload["instance"] = hex.EncodeToString(fp[:])
	}
	raw, _ := json.Marshal(payload)
	digest := sha256.Sum256(raw)
	sig, _ := ecdsa.SignASN1(rand.Reader, key, digest[:])
	enc := base64.RawURLEncoding.EncodeToString
	env, _ := json.Marshal(Envelope{P: enc(raw), S: enc(sig), Key: enc(spki)})
	f, err := os.Create(path)
	if err != nil {
		t.Fatal(err)
	}
	z := zip.NewWriter(f)
	files["manifest.json"] = env
	for name, data := range files {
		w, _ := z.Create(name)
		w.Write(data)
	}
	z.Close()
	f.Close()
}

type fixture struct {
	dir, base, dev string
	system, delta  []byte
	key            *ecdsa.PrivateKey
}

func newFixture(t *testing.T) *fixture {
	key, _ := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	fx := &fixture{dir: t.TempDir(), system: []byte(strings.Repeat("S", 10000)), delta: []byte("delta"), key: key}
	vbmeta := []byte("vbmeta")
	fx.base = filepath.Join(fx.dir, "base.lvsimg")
	writeArchive(t, fx.base, key, map[string]any{"t": "lvsimg", "v": 1, "kind": "base", "release": "R1",
		"product": "akita_row_wifi", "partitions": []map[string]any{
			{"name": "vbmeta", "file": "vbmeta.img", "bytes": len(vbmeta), "sha256": hexsum(vbmeta)},
			{"name": "system", "file": "system.img", "bytes": len(fx.system), "sha256": hexsum(fx.system)}}},
		map[string][]byte{"vbmeta.img": vbmeta, "system.img": fx.system})
	fx.dev = filepath.Join(fx.dir, "0001-1.lvsimg")
	writeArchive(t, fx.dev, key, map[string]any{"t": "lvsimg", "v": 1, "kind": "license", "license": "0001",
		"build": 1, "release": "R1", "product": "akita_row_wifi",
		"base":          map[string]any{"partition": "system", "sha256": hexsum(fx.system), "bytes": len(fx.system)},
		"delta":         map[string]any{"file": "system.delta.simg", "bytes": len(fx.delta), "sha256": hexsum(fx.delta)},
		"system_sha256": strings.Repeat("a", 64)},
		map[string][]byte{"system.delta.simg": fx.delta})
	return fx
}

func TestOpenPairExtract(t *testing.T) {
	fx := newFixture(t)
	c := &common{base: fx.base, device: fx.dev}
	base, dev, err := openPair(c)
	if err != nil {
		t.Fatal(err)
	}
	defer base.Close()
	defer dev.Close()
	files, err := extract(context.Background(), base, dev, t.TempDir(), []string{"vbmeta"}, nil)
	if err != nil {
		t.Fatal(err)
	}
	if len(files) != 2 || files[0].partition != "system" || files[1].partition != "system" ||
		!strings.HasSuffix(files[1].path, "system.delta.simg") {
		t.Fatalf("unexpected flash plan %+v", files)
	}
}

func TestTamperedManifestIsRejected(t *testing.T) {
	fx := newFixture(t)
	other, _ := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	// valid archive from another instance: pairing fails
	foreign := filepath.Join(fx.dir, "foreign.lvsimg")
	writeArchive(t, foreign, other, map[string]any{"t": "lvsimg", "v": 1, "kind": "license", "release": "R1",
		"product":       "akita_row_wifi",
		"base":          map[string]any{"partition": "system", "sha256": hexsum(fx.system)},
		"delta":         map[string]any{"file": "d.simg", "sha256": hexsum(fx.delta)},
		"system_sha256": strings.Repeat("a", 64)}, map[string][]byte{"d.simg": fx.delta})
	if _, _, err := openPair(&common{base: fx.base, device: foreign}); err == nil || !strings.Contains(err.Error(), "different Citadel") {
		t.Fatalf("expected instance mismatch, got %v", err)
	}
	// manifest claiming another instance than its key
	bad := filepath.Join(fx.dir, "bad.lvsimg")
	writeArchive(t, bad, fx.key, map[string]any{"t": "lvsimg", "v": 1, "kind": "base", "instance": strings.Repeat("0", 64),
		"partitions": []map[string]any{}}, map[string][]byte{})
	if _, err := OpenArchive(bad); err == nil {
		t.Fatal("expected rejection")
	}
	// signature broken: payload swapped
	z, _ := zip.OpenReader(fx.base)
	var env Envelope
	for _, f := range z.File {
		if f.Name == "manifest.json" {
			r, _ := f.Open()
			json.NewDecoder(r).Decode(&env)
			r.Close()
		}
	}
	z.Close()
	raw, _ := base64.RawURLEncoding.DecodeString(env.P)
	env.P = base64.RawURLEncoding.EncodeToString([]byte(strings.Replace(string(raw), `"R1"`, `"R2"`, 1)))
	data, _ := json.Marshal(env)
	forged := filepath.Join(fx.dir, "forged.lvsimg")
	f, _ := os.Create(forged)
	w := zip.NewWriter(f)
	m, _ := w.Create("manifest.json")
	m.Write(data)
	w.Close()
	f.Close()
	if _, err := OpenArchive(forged); err == nil || !strings.Contains(err.Error(), "signature") {
		t.Fatalf("expected signature error, got %v", err)
	}
}

func TestCorruptEntryIsRejected(t *testing.T) {
	fx := newFixture(t)
	a, err := OpenArchive(fx.base)
	if err != nil {
		t.Fatal(err)
	}
	defer a.Close()
	if _, err := a.Extract("system.img", t.TempDir(), strings.Repeat("0", 64), 0, nil); err == nil {
		t.Fatal("expected SHA-256 mismatch")
	}
}

func TestReleaseMismatch(t *testing.T) {
	fx := newFixture(t)
	dev := filepath.Join(fx.dir, "other-release.lvsimg")
	writeArchive(t, dev, fx.key, map[string]any{"t": "lvsimg", "v": 1, "kind": "license", "release": "R0",
		"product":       "akita_row_wifi",
		"base":          map[string]any{"partition": "system", "sha256": strings.Repeat("b", 64)},
		"delta":         map[string]any{"file": "d.simg", "sha256": hexsum(fx.delta)},
		"system_sha256": strings.Repeat("a", 64)}, map[string][]byte{"d.simg": fx.delta})
	if _, _, err := openPair(&common{base: fx.base, device: dev}); err == nil || !strings.Contains(err.Error(), "R0") {
		t.Fatalf("expected release mismatch, got %v", err)
	}
}

func TestUnreachableCitadel(t *testing.T) {
	cases := []struct {
		url, variant string
		bad          bool
	}{
		{"", "", false}, // built before Citadel 0.5: not judged
		{"https://citadel.example.org", "closed", false},
		{"http://127.0.0.1:18080", "dev", false}, // adb reverse
		{"http://127.0.0.1:18080", "closed", true},
		{"http://localhost:8000", "", true},
		{"", "closed", true},
	}
	for _, c := range cases {
		m := Manifest{Kind: "license", CitadelURL: c.url, Variant: c.variant}
		if got := UnreachableCitadel(m) != ""; got != c.bad {
			t.Errorf("%q %q: got %v, want %v", c.url, c.variant, got, c.bad)
		}
	}
	if UnreachableCitadel(Manifest{Kind: "base", CitadelURL: "http://127.0.0.1"}) != "" {
		t.Error("base archives carry no URL")
	}
}
