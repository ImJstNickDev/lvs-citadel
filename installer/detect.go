package main

// Finding the images when no paths are given: in the current folder, next to the program
// and in the download cache. With --license and a Citadel sign-in, the license's newest
// image (and its base archive) is downloaded when it is not here yet.

import (
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
)

type foundImage struct {
	path        string
	m           Manifest
	fingerprint string
	mod         int64
}

func searchDirs(s *session) []string {
	var dirs []string
	if wd, err := os.Getwd(); err == nil {
		dirs = append(dirs, wd)
	}
	if self, err := os.Executable(); err == nil {
		dirs = append(dirs, filepath.Dir(self))
	}
	if s != nil {
		if d, err := cacheDir(s.URL); err == nil {
			dirs = append(dirs, d)
		}
	} else if root, err := os.UserCacheDir(); err == nil {
		// signed out: what was downloaded from any Citadel is still usable
		subs, _ := filepath.Glob(filepath.Join(root, "lvs-installer", "*"))
		dirs = append(dirs, subs...)
	}
	// the same folder reached two ways counts once
	seen := map[string]bool{}
	out := dirs[:0]
	for _, d := range dirs {
		if r, err := filepath.EvalSymlinks(d); err == nil {
			d = r
		}
		if !seen[d] {
			seen[d] = true
			out = append(out, d)
		}
	}
	return out
}

// scanImages opens every .lvsimg in dirs (only the manifest is read and checked).
func scanImages(dirs []string) []foundImage {
	var out []foundImage
	for _, d := range dirs {
		paths, _ := filepath.Glob(filepath.Join(d, "*.lvsimg"))
		for _, p := range paths {
			a, err := OpenArchive(p)
			if err != nil {
				continue
			}
			f := foundImage{path: p, m: a.Manifest, fingerprint: a.Fingerprint}
			a.Close()
			if st, err := os.Stat(p); err == nil {
				f.mod = st.ModTime().Unix()
			}
			out = append(out, f)
		}
	}
	return out
}

func licensesOf(imgs []foundImage) []string {
	set := map[string]bool{}
	for _, i := range imgs {
		set[i.m.License] = true
	}
	var out []string
	for l := range set {
		out = append(out, l)
	}
	sort.Strings(out)
	return out
}

// newestDevice is the image with the highest build number.
func newestDevice(imgs []foundImage) foundImage {
	best := imgs[0]
	for _, i := range imgs[1:] {
		if i.m.Build > best.m.Build {
			best = i
		}
	}
	return best
}

func baseFor(imgs []foundImage, release, fingerprint string) *foundImage {
	var best *foundImage
	for i := range imgs {
		f := &imgs[i]
		if f.m.Kind == "base" && f.m.Release == release && f.fingerprint == fingerprint && (best == nil || f.mod > best.mod) {
			best = f
		}
	}
	return best
}

// pickImages fills c.base and c.device when they were not given.
func pickImages(c *common, needBase bool) error {
	s := loadSession()
	dirs := searchDirs(s)
	found := scanImages(dirs)
	license := ""
	if c.license != "" {
		license = normLicense(c.license)
	}

	if c.device == "" {
		var devs []foundImage
		for _, f := range found {
			if f.m.Kind == "license" && (license == "" || f.m.License == license) {
				devs = append(devs, f)
			}
		}
		switch {
		case license != "" && s != nil:
			// signed in: use Citadel's newest image of the license, downloading it if needed
			lic, err := s.find(license)
			if err != nil {
				return err
			}
			for _, d := range devs {
				if d.m.Build == lic.Image.ID {
					c.device = d.path
				}
			}
			if c.device == "" {
				if len(devs) > 0 {
					fmt.Printf("Citadel has a newer image for license %s (%d): downloading it.\n", license, lic.Image.ID)
				}
				base, dev, err := s.fetch(license, "", nil)
				if err != nil {
					return err
				}
				c.device = dev
				if c.base == "" {
					c.base = base
				}
			}
		case len(devs) == 0 && license != "":
			return fmt.Errorf("no image for license %s in %s; sign in to download it: lvs-installer login CITADEL-ADDRESS",
				license, strings.Join(dirs, ", "))
		case len(devs) == 0:
			return fmt.Errorf("no device image (.lvsimg) in %s: download one from Citadel, or use --license NNNN "+
				"after lvs-installer login, or give --base and --device", strings.Join(dirs, ", "))
		default:
			if ls := licensesOf(devs); len(ls) > 1 {
				return fmt.Errorf("images of several licenses found (%s): choose one with --license", strings.Join(ls, ", "))
			}
			c.device = newestDevice(devs).path
		}
	}

	if needBase && c.base == "" {
		dev, err := OpenArchive(c.device)
		if err != nil {
			return err
		}
		release, fp, lic := dev.Manifest.Release, dev.Fingerprint, dev.Manifest.License
		dev.Close()
		if b := baseFor(found, release, fp); b != nil {
			c.base = b.path
		} else if s != nil {
			remote, err := s.find(lic)
			if err != nil {
				return err
			}
			if remote.Base.Release != release {
				return fmt.Errorf("no base archive for release %s here, and Citadel has moved license %s to %s: "+
					"use --license %s to get the new image", release, lic, remote.Base.Release, lic)
			}
			dir, err := cacheDir(s.URL)
			if err != nil {
				return err
			}
			if c.base, err = s.download(*remote.Base, dir, "base "+release, nil); err != nil {
				return err
			}
		} else {
			return fmt.Errorf("no base archive for release %s in %s: download it from Citadel's Images page "+
				"(or sign in with lvs-installer login)", release, strings.Join(dirs, ", "))
		}
	}

	if c.base != "" {
		fmt.Printf("Base         %s\n", c.base)
	}
	fmt.Printf("Device       %s\n\n", c.device)
	return nil
}
