package main

import (
	"archive/zip"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

// Envelope is manifest.json: a payload signed by the Citadel instance key.
type Envelope struct {
	P   string `json:"p"`
	S   string `json:"s"`
	Key string `json:"key"`
}

type PartitionEntry struct {
	Name   string `json:"name"`
	File   string `json:"file"`
	Bytes  int64  `json:"bytes"`
	SHA256 string `json:"sha256"`
}

type Manifest struct {
	T          string           `json:"t"`
	V          int              `json:"v"`
	Kind       string           `json:"kind"`
	Release    string           `json:"release"`
	Device     string           `json:"device"`
	Product    string           `json:"product"`
	Instance   string           `json:"instance"`
	Partitions []PartitionEntry `json:"partitions"` // base
	License    string           `json:"license"`    // device image
	Build      int              `json:"build"`
	Base       struct {
		Partition string `json:"partition"`
		SHA256    string `json:"sha256"`
		Bytes     int64  `json:"bytes"`
	} `json:"base"`
	Delta struct {
		File   string `json:"file"`
		Bytes  int64  `json:"bytes"`
		SHA256 string `json:"sha256"`
	} `json:"delta"`
	SystemSHA256 string `json:"system_sha256"`
	CitadelURL   string `json:"citadel_url"` // where the tablet will look for Citadel (since Citadel 0.5)
	Variant      string `json:"variant"`     // "dev" (open USB debugging) or "closed"
	Sentinel     string `json:"sentinel"`
	Apps         []struct {
		Package string `json:"package"`
		Version string `json:"version"`
	} `json:"apps"`
}

// Archive is an opened and verified .lvsimg file.
type Archive struct {
	Path        string
	Manifest    Manifest
	Fingerprint string // SHA-256 of the instance key (SPKI)
	zip         *zip.ReadCloser
}

var (
	safeName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`)
	partName = regexp.MustCompile(`^[a-z][a-z0-9_]{0,31}$`)
	sha256Re = regexp.MustCompile(`^[0-9a-f]{64}$`)
)

func unb64(s string) ([]byte, error) { return base64.RawURLEncoding.DecodeString(s) }

// OpenArchive opens an .lvsimg, checks the manifest signature and its structure.
// File contents are hashed later, while they are extracted.
func OpenArchive(path string) (*Archive, error) {
	z, err := zip.OpenReader(path)
	if err != nil {
		return nil, fmt.Errorf("%s: not an .lvsimg archive: %w", filepath.Base(path), err)
	}
	a := &Archive{Path: path, zip: z}
	if err := a.load(); err != nil {
		z.Close()
		return nil, fmt.Errorf("%s: %w", filepath.Base(path), err)
	}
	return a, nil
}

func (a *Archive) Close() error { return a.zip.Close() }

func (a *Archive) entry(name string) *zip.File {
	for _, f := range a.zip.File {
		if f.Name == name {
			return f
		}
	}
	return nil
}

func (a *Archive) load() error {
	f := a.entry("manifest.json")
	if f == nil {
		return errors.New("manifest.json missing")
	}
	r, err := f.Open()
	if err != nil {
		return err
	}
	raw, err := io.ReadAll(io.LimitReader(r, 1<<20))
	r.Close()
	if err != nil {
		return err
	}
	var env Envelope
	if err := json.Unmarshal(raw, &env); err != nil {
		return fmt.Errorf("manifest.json: %w", err)
	}
	payload, err1 := unb64(env.P)
	sig, err2 := unb64(env.S)
	spki, err3 := unb64(env.Key)
	if err := errors.Join(err1, err2, err3); err != nil {
		return fmt.Errorf("manifest.json: bad encoding: %w", err)
	}
	pub, err := x509.ParsePKIXPublicKey(spki)
	if err != nil {
		return fmt.Errorf("manifest key: %w", err)
	}
	ec, ok := pub.(*ecdsa.PublicKey)
	if !ok || ec.Curve != elliptic.P256() {
		return errors.New("manifest key is not ECDSA P-256")
	}
	digest := sha256.Sum256(payload)
	if !ecdsa.VerifyASN1(ec, digest[:], sig) {
		return errors.New("manifest signature is not valid")
	}
	fp := sha256.Sum256(spki)
	a.Fingerprint = hex.EncodeToString(fp[:])
	if err := json.Unmarshal(payload, &a.Manifest); err != nil {
		return fmt.Errorf("manifest payload: %w", err)
	}
	m := &a.Manifest
	if m.T != "lvsimg" || m.V != 1 {
		return errors.New("unsupported manifest type or version")
	}
	if m.Instance != a.Fingerprint {
		return errors.New("manifest instance does not match its key")
	}
	switch m.Kind {
	case "base":
		if len(m.Partitions) == 0 {
			return errors.New("base archive without partitions")
		}
		seen := map[string]bool{}
		for _, p := range m.Partitions {
			if !partName.MatchString(p.Name) || !safeName.MatchString(p.File) || !sha256Re.MatchString(p.SHA256) || seen[p.Name] {
				return fmt.Errorf("invalid partition entry %q", p.Name)
			}
			seen[p.Name] = true
			if a.entry(p.File) == nil {
				return fmt.Errorf("%s missing from the archive", p.File)
			}
		}
		if !seen["system"] {
			return errors.New("base archive without system")
		}
	case "license":
		if m.Base.Partition != "system" || !sha256Re.MatchString(m.Base.SHA256) || !sha256Re.MatchString(m.Delta.SHA256) ||
			!sha256Re.MatchString(m.SystemSHA256) || !safeName.MatchString(m.Delta.File) {
			return errors.New("invalid device manifest")
		}
		if a.entry(m.Delta.File) == nil {
			return fmt.Errorf("%s missing from the archive", m.Delta.File)
		}
	default:
		return fmt.Errorf("unknown archive kind %q", m.Kind)
	}
	return nil
}

// System returns the base archive's system entry.
func (a *Archive) System() PartitionEntry {
	for _, p := range a.Manifest.Partitions {
		if p.Name == "system" {
			return p
		}
	}
	return PartitionEntry{}
}

// Pair checks that a device archive belongs to a base archive.
func Pair(base, dev *Archive) error {
	if base.Manifest.Kind != "base" {
		return fmt.Errorf("%s is not a base archive", filepath.Base(base.Path))
	}
	if dev == nil {
		return nil
	}
	if dev.Manifest.Kind != "license" {
		return fmt.Errorf("%s is not a device archive", filepath.Base(dev.Path))
	}
	if base.Fingerprint != dev.Fingerprint {
		return errors.New("the two archives come from different Citadel instances")
	}
	if dev.Manifest.Release != base.Manifest.Release || dev.Manifest.Base.SHA256 != base.System().SHA256 {
		return fmt.Errorf("device image needs OS release %s, base archive is %s", dev.Manifest.Release, base.Manifest.Release)
	}
	if dev.Manifest.Product != base.Manifest.Product {
		return errors.New("device and base archives are for different products")
	}
	return nil
}

// Extract writes an entry to dir and checks its SHA-256 (and size, when known).
func (a *Archive) Extract(name, dir, wantSHA string, wantBytes int64, progress func(done, total int64)) (string, error) {
	return a.ExtractContext(context.Background(), name, dir, wantSHA, wantBytes, progress)
}

// ExtractContext is Extract that stops (and removes the partial file) when ctx ends.
func (a *Archive) ExtractContext(ctx context.Context, name, dir, wantSHA string, wantBytes int64,
	progress func(done, total int64)) (string, error) {
	f := a.entry(name)
	if f == nil {
		return "", fmt.Errorf("%s missing from the archive", name)
	}
	r, err := f.Open()
	if err != nil {
		return "", err
	}
	defer r.Close()
	// dir == "": verify only, nothing is written
	out := ""
	var w io.WriteCloser = nopCloser{io.Discard}
	if dir != "" {
		out = filepath.Join(dir, name)
		if w, err = os.Create(out); err != nil {
			return "", err
		}
	}
	h := sha256.New()
	total := int64(f.UncompressedSize64)
	var done int64
	buf := make([]byte, 4<<20)
	for {
		if err := ctx.Err(); err != nil {
			w.Close()
			if out != "" {
				os.Remove(out)
			}
			return "", err
		}
		n, rerr := r.Read(buf)
		if n > 0 {
			h.Write(buf[:n])
			if _, err := w.Write(buf[:n]); err != nil {
				w.Close()
				return "", err
			}
			done += int64(n)
			if progress != nil {
				progress(done, total)
			}
		}
		if rerr == io.EOF {
			break
		}
		if rerr != nil {
			w.Close()
			return "", rerr
		}
	}
	if err := w.Close(); err != nil {
		return "", err
	}
	if got := hex.EncodeToString(h.Sum(nil)); got != wantSHA {
		if out != "" {
			os.Remove(out)
		}
		return "", fmt.Errorf("%s: SHA-256 mismatch (archive damaged?)", name)
	}
	if wantBytes > 0 && done != wantBytes {
		os.Remove(out)
		return "", fmt.Errorf("%s: size mismatch", name)
	}
	return out, nil
}

type nopCloser struct{ io.Writer }

func (nopCloser) Close() error { return nil }

// localURL reports whether a tablet could reach this Citadel URL only over adb reverse:
// empty, or on the PC itself.
func localURL(raw string) bool {
	u, err := url.Parse(raw)
	if err != nil {
		return true
	}
	h := u.Hostname()
	return h == "" || h == "localhost" || h == "::1" || strings.HasPrefix(h, "127.")
}

// UnreachableCitadel explains why a device image could never activate, or returns "":
// a closed release (no USB debugging, so no adb reverse) pointing at a local Citadel.
// Images built before Citadel 0.5 do not record the URL and are not judged.
func UnreachableCitadel(m Manifest) string {
	if m.Kind != "license" || m.CitadelURL == "" && m.Variant == "" {
		return ""
	}
	if m.Variant != "dev" && localURL(m.CitadelURL) {
		return fmt.Sprintf("the image points at Citadel %q, on the PC that built it, and the release is closed: "+
			"the tablet could never reach Citadel to activate. Set the public URL in Citadel and build the image again",
			m.CitadelURL)
	}
	return ""
}
