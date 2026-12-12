package main

// What the installer keeps on disk (Settings › Spazio su disco): downloaded archives,
// unfinished downloads and unpacked images left by an interrupted write. Only those are
// ever removed, and only inside the cache and the chosen work folder.

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strings"
)

type cacheEntry struct {
	Path    string `json:"path"`
	Kind    string `json:"kind"` // "base", "license", "partial", "work"
	Release string `json:"release,omitempty"`
	License string `json:"license,omitempty"`
	Build   int    `json:"build,omitempty"`
	Bytes   int64  `json:"bytes"`
	Unused  bool   `json:"unused"` // nothing here needs it any more: safe to remove
}

func cacheRoot() (string, error) {
	d, err := os.UserCacheDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(d, "lvs-installer"), nil
}

// cacheFolders are the folders whose installer files may be listed and removed.
func cacheFolders() []string {
	var dirs []string
	if root, err := cacheRoot(); err == nil {
		subs, _ := filepath.Glob(filepath.Join(root, "*"))
		for _, s := range subs {
			if st, err := os.Stat(s); err == nil && st.IsDir() && !strings.HasPrefix(filepath.Base(s), ".lvs-installer-") {
				dirs = append(dirs, s)
			}
		}
		dirs = append(dirs, root)
	}
	if w := loadPrefs().Workdir; w != "" {
		dirs = append(dirs, w)
	}
	return dirs
}

// listCache lists the installer's files; used = the archives the images found anywhere need.
func listCache() []cacheEntry {
	dirs := cacheFolders()
	found := scanImages(dirs)
	everywhere := scanImages(searchDirs(nil))
	newest := map[string]int{}
	for _, f := range everywhere {
		if f.m.Kind == "license" && f.m.Build > newest[f.m.License] {
			newest[f.m.License] = f.m.Build
		}
	}
	var out []cacheEntry
	for _, f := range found {
		e := cacheEntry{Path: f.path, Kind: f.m.Kind, Release: f.m.Release, License: f.m.License, Build: f.m.Build,
			Bytes: fileSize(f.path)}
		if f.m.Kind == "license" {
			e.Unused = f.m.Build < newest[f.m.License]
		} else {
			e.Unused = true
			for _, d := range everywhere {
				if d.m.Kind == "license" && d.m.Build == newest[d.m.License] && d.m.Release == f.m.Release &&
					d.fingerprint == f.fingerprint {
					e.Unused = false
				}
			}
		}
		out = append(out, e)
	}
	for _, d := range dirs {
		parts, _ := filepath.Glob(filepath.Join(d, "*.lvsimg.part"))
		for _, p := range parts {
			out = append(out, cacheEntry{Path: p, Kind: "partial", Bytes: fileSize(p), Unused: true})
		}
		work, _ := filepath.Glob(filepath.Join(d, ".lvs-installer-*"))
		for _, w := range work {
			out = append(out, cacheEntry{Path: w, Kind: "work", Bytes: dirSize(w), Unused: true})
		}
	}
	sort.SliceStable(out, func(i, j int) bool { return out[i].Bytes > out[j].Bytes })
	return out
}

func fileSize(p string) int64 {
	if st, err := os.Stat(p); err == nil {
		return st.Size()
	}
	return 0
}

func dirSize(dir string) int64 {
	var n int64
	filepath.WalkDir(dir, func(_ string, d fs.DirEntry, err error) error {
		if err == nil && !d.IsDir() {
			if info, err := d.Info(); err == nil {
				n += info.Size()
			}
		}
		return nil
	})
	return n
}

// removeCached deletes installer files; anything else, or outside its folders, is refused.
func removeCached(paths []string) (int64, error) {
	allowed := map[string]bool{}
	for _, d := range cacheFolders() {
		if r, err := filepath.Abs(d); err == nil {
			allowed[r] = true
		}
	}
	var freed int64
	for _, p := range paths {
		abs, err := filepath.Abs(p)
		if err != nil {
			return freed, err
		}
		name := filepath.Base(abs)
		ok := strings.HasSuffix(name, ".lvsimg") || strings.HasSuffix(name, ".lvsimg.part") ||
			strings.HasPrefix(name, ".lvs-installer-")
		if !ok || !allowed[filepath.Dir(abs)] {
			return freed, fmt.Errorf("%s is not one of the installer's files", p)
		}
		st, err := os.Lstat(abs)
		if errors.Is(err, os.ErrNotExist) {
			continue
		}
		if err != nil {
			return freed, err
		}
		if st.IsDir() {
			n := dirSize(abs)
			if err := os.RemoveAll(abs); err != nil {
				return freed, err
			}
			freed += n
		} else {
			if err := os.Remove(abs); err != nil {
				return freed, err
			}
			freed += st.Size()
		}
	}
	return freed, nil
}

// workFolder is where the next write unpacks the images (see Write).
func workFolder(basePath string) string {
	if w := loadPrefs().Workdir; w != "" {
		return w
	}
	if basePath != "" {
		return filepath.Dir(basePath)
	}
	if root, err := cacheRoot(); err == nil {
		return root
	}
	return os.TempDir()
}

// existingParent is dir, or its nearest parent that exists (a work folder may not exist yet).
func existingParent(dir string) string {
	for d := dir; ; d = filepath.Dir(d) {
		if _, err := os.Stat(d); err == nil || filepath.Dir(d) == d {
			return d
		}
	}
}
