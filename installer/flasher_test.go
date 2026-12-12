package main

import (
	"os"
	"path/filepath"
	"runtime"
	"sync"
	"testing"
)

type recorder struct {
	mu     sync.Mutex
	phases []string
	lines  []string
	prog   [][2]int64
}

func (r *recorder) Phase(l string)  { r.mu.Lock(); r.phases = append(r.phases, l); r.mu.Unlock() }
func (r *recorder) Output(l string) { r.mu.Lock(); r.lines = append(r.lines, l); r.mu.Unlock() }
func (r *recorder) Progress(_ string, d, t int64) {
	r.mu.Lock()
	r.prog = append(r.prog, [2]int64{d, t})
	r.mu.Unlock()
}

func TestStreamTurnsChunksIntoProgress(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("a shell script stands in for fastboot")
	}
	fake := filepath.Join(t.TempDir(), "fastboot")
	os.WriteFile(fake, []byte("#!/bin/sh\nprintf \"Sending sparse 'system' 1/3 (65532 KB)\\r\\nWriting 'system'\\n\"\n"+
		"echo \"Sending sparse 'system' 3/3 (100 KB)\" >&2\necho OKAY\n"), 0o755)
	r := &recorder{}
	if err := (Fastboot{Bin: fake}).Stream(r, "system", "flash", "system", "x.img"); err != nil {
		t.Fatal(err)
	}
	if len(r.lines) != 4 || r.lines[3] != "OKAY" {
		t.Fatalf("lines %q", r.lines)
	}
	if len(r.prog) != 2 || r.prog[0] != [2]int64{0, 3} || r.prog[1] != [2]int64{2, 3} {
		t.Fatalf("progress %v", r.prog)
	}
	bad := filepath.Join(t.TempDir(), "fastboot")
	os.WriteFile(bad, []byte("#!/bin/sh\necho 'FAILED (remote: locked)'\nexit 1\n"), 0o755)
	if err := (Fastboot{Bin: bad}).Stream(r, "", "flash", "lk", "lk.img"); err == nil {
		t.Fatal("a failing fastboot must fail")
	}
}
