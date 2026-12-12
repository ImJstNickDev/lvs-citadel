package main

// The installer's own preferences (the GUI's Settings): which fastboot, where images are
// unpacked, the language. The Citadel sign-in stays in citadel.json.

import (
	"encoding/json"
	"os"
	"path/filepath"
)

type prefs struct {
	Fastboot string `json:"fastboot,omitempty"` // a fastboot chosen by hand; "" = the downloaded one, then PATH
	Workdir  string `json:"workdir,omitempty"`  // where images are unpacked (~5 GB); "" = next to the base archive
	Lang     string `json:"lang,omitempty"`     // "it", "en" or "" (the system's)
}

func prefsFile() (string, error) {
	d, err := os.UserConfigDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(d, "lvs-installer", "settings.json"), nil
}

func loadPrefs() prefs {
	var p prefs
	if f, err := prefsFile(); err == nil {
		if raw, err := os.ReadFile(f); err == nil {
			json.Unmarshal(raw, &p)
		}
	}
	return p
}

func savePrefs(p prefs) error {
	f, err := prefsFile()
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(f), 0o700); err != nil {
		return err
	}
	raw, _ := json.MarshalIndent(p, "", "  ")
	return os.WriteFile(f, raw, 0o600)
}
