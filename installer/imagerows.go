package main

// The rows of the GUI's image tables: Citadel's licenses (when signed in) merged with the
// archives found on this computer, or the local archives alone.

import (
	"path/filepath"
	"sort"
)

type imageRow struct {
	License     string `json:"license"`
	Label       string `json:"label"`
	Image       int    `json:"image"`
	Release     string `json:"release"`
	Sentinel    string `json:"sentinel"`
	Local       bool   `json:"local"`        // device image and base archive are both here
	Download    int64  `json:"download"`     // bytes still to download (remote rows)
	Revoked     bool   `json:"revoked"`      // revoked on Citadel
	BaseMissing bool   `json:"base_missing"` // local device image without its base archive
	Device      string `json:"device"`       // paths, for local rows
	Base        string `json:"base"`
	File        string `json:"file"` // device archive's file name
	Dir         string `json:"dir"`  // and its folder
}

// listImageRows returns Citadel's rows (s != nil) followed by local licenses Citadel does
// not list; dirs are searched besides the usual places (files the user picked or dropped).
func listImageRows(s *session, dirs []string) ([]imageRow, error) {
	found := scanImages(append(searchDirs(s), dirs...))
	local := map[string]foundImage{}
	for _, f := range found {
		if f.m.Kind != "license" {
			continue
		}
		if cur, ok := local[f.m.License]; !ok || f.m.Build > cur.m.Build {
			local[f.m.License] = f
		}
	}
	var out []imageRow
	var remoteErr error
	seen := map[string]bool{}
	if s != nil {
		remote, err := s.images()
		remoteErr = err
		for _, r := range remote {
			seen[r.License] = true
			row := imageRow{License: r.License, Label: r.Label, Image: r.Image.ID, Release: r.Image.Release,
				Revoked: r.Revoked}
			if f, ok := local[r.License]; ok && f.m.Build == r.Image.ID {
				if b := baseFor(found, f.m.Release, f.fingerprint); b != nil {
					fillLocal(&row, f, b)
					out = append(out, row)
					continue
				}
			}
			row.Download = r.Image.Bytes
			if r.Base != nil && !haveFile(found, r.Base.File) {
				row.Download += r.Base.Bytes
			}
			out = append(out, row)
		}
	}
	var extra []imageRow
	for lic, f := range local {
		if seen[lic] {
			continue
		}
		row := imageRow{License: lic, Image: f.m.Build, Release: f.m.Release}
		fillLocal(&row, f, baseFor(found, f.m.Release, f.fingerprint))
		extra = append(extra, row)
	}
	sort.Slice(extra, func(i, j int) bool { return extra[i].License < extra[j].License })
	return append(out, extra...), remoteErr
}

func fillLocal(row *imageRow, f foundImage, base *foundImage) {
	row.Sentinel = f.m.Sentinel
	row.Device, row.File, row.Dir = f.path, filepath.Base(f.path), filepath.Dir(f.path)
	if base == nil {
		row.BaseMissing = true
		return
	}
	row.Local, row.Base = true, base.path
}
