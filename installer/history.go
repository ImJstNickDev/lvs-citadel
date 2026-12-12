package main

// The installations made from this computer (Settings › Registro): one JSON file each, with
// fastboot's full output, so a failed one can be read again later.

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"
)

const (
	historyKeep    = 200   // installations kept; older ones are removed
	historyMaxLine = 20000 // output lines kept per installation
)

type installRecord struct {
	ID      string   `json:"id"`
	Start   int64    `json:"start"`
	Seconds int64    `json:"seconds"`
	Serial  string   `json:"serial"`
	License string   `json:"license"`
	Image   int      `json:"image"`
	Mode    string   `json:"mode"`   // "update" or "new"
	Result  string   `json:"result"` // "ok", "failed", "stopped"
	Error   string   `json:"error,omitempty"`
	Log     []string `json:"log,omitempty"`

	mu sync.Mutex
}

func historyDir() (string, error) {
	d, err := os.UserConfigDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(d, "lvs-installer", "history"), nil
}

func newRecord(serial, license string, image int, mode string) *installRecord {
	now := time.Now()
	return &installRecord{ID: now.Format("20060102-150405") + "-" + recordName(serial), Start: now.Unix(),
		Serial: serial, License: license, Image: image, Mode: mode}
}

func recordName(s string) string {
	return strings.Map(func(r rune) rune {
		if r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z' || r >= '0' && r <= '9' || r == '-' {
			return r
		}
		return '_'
	}, s)
}

func (r *installRecord) add(line string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if len(r.Log) < historyMaxLine {
		r.Log = append(r.Log, line)
	}
}

// finish stores the record and drops the oldest ones beyond historyKeep.
func (r *installRecord) finish(err error, stopped bool) error {
	r.mu.Lock()
	r.Seconds = time.Now().Unix() - r.Start
	switch {
	case stopped:
		r.Result = "stopped"
	case err != nil:
		r.Result, r.Error = "failed", err.Error()
	default:
		r.Result = "ok"
	}
	raw, _ := json.MarshalIndent(r, "", " ")
	r.mu.Unlock()
	dir, derr := historyDir()
	if derr != nil {
		return derr
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(dir, r.ID+".json"), raw, 0o600); err != nil {
		return err
	}
	names, _ := filepath.Glob(filepath.Join(dir, "*.json"))
	sort.Strings(names) // ids start with the time
	for len(names) > historyKeep {
		os.Remove(names[0])
		names = names[1:]
	}
	return nil
}

// listHistory returns the installations, newest first, without their output.
func listHistory() []*installRecord {
	dir, err := historyDir()
	if err != nil {
		return nil
	}
	names, _ := filepath.Glob(filepath.Join(dir, "*.json"))
	var out []*installRecord
	for _, n := range names {
		if r, err := readRecord(n); err == nil {
			r.Log = nil
			out = append(out, r)
		}
	}
	sort.Slice(out, func(i, j int) bool { return out[i].ID > out[j].ID })
	return out
}

func loadRecord(id string) (*installRecord, error) {
	if id != recordName(id) || id == "" {
		return nil, fmt.Errorf("no installation %q", id)
	}
	dir, err := historyDir()
	if err != nil {
		return nil, err
	}
	return readRecord(filepath.Join(dir, id+".json"))
}

func readRecord(path string) (*installRecord, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var r installRecord
	if err := json.Unmarshal(raw, &r); err != nil {
		return nil, err
	}
	return &r, nil
}
