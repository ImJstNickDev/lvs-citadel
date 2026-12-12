package main

// Signing in to LVS Citadel with a code (like a TV app) and downloading images into a cache.
//
// The installer asks Citadel for a link, shows the code and the /connect address, and waits;
// someone signed in to Citadel types the code and allows it. The token it receives can only
// list and download images; it is kept in the user's config folder (citadel.json, 0600).

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"time"
)

type session struct {
	URL       string `json:"url"`
	Token     string `json:"token"`
	User      string `json:"user"`
	Instance  string `json:"instance"`
	ExpiresAt int64  `json:"expires_at"`
}

type remoteImage struct {
	ID      int    `json:"id"`
	Release string `json:"release"`
	Bytes   int64  `json:"bytes"`
	SHA256  string `json:"sha256"`
	File    string `json:"file"`
}

type remoteLicense struct {
	License string       `json:"license"`
	Label   string       `json:"label"`
	Revoked bool         `json:"revoked"`
	Image   remoteImage  `json:"image"`
	Base    *remoteImage `json:"base"`
}

var apiClient = &http.Client{Timeout: 30 * time.Second}

// downloads have no overall time limit; a server that stops answering ends them
var fileClient = &http.Client{Transport: &http.Transport{
	Proxy:                 http.ProxyFromEnvironment,
	ResponseHeaderTimeout: 60 * time.Second,
	IdleConnTimeout:       90 * time.Second,
}}

func configFile() (string, error) {
	d, err := os.UserConfigDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(d, "lvs-installer", "citadel.json"), nil
}

// cacheDir is where downloaded images are kept, one folder per Citadel host.
func cacheDir(citadelURL string) (string, error) {
	d, err := os.UserCacheDir()
	if err != nil {
		return "", err
	}
	host := "citadel"
	if u, err := url.Parse(citadelURL); err == nil && u.Host != "" {
		host = strings.ReplaceAll(u.Host, ":", "_")
	}
	return filepath.Join(d, "lvs-installer", host), nil
}

// loadSession returns the saved sign-in, or nil when there is none (or it expired).
func loadSession() *session {
	p, err := configFile()
	if err != nil {
		return nil
	}
	raw, err := os.ReadFile(p)
	if err != nil {
		return nil
	}
	var s session
	if json.Unmarshal(raw, &s) != nil || s.Token == "" || s.URL == "" {
		return nil
	}
	if s.ExpiresAt > 0 && time.Now().Unix() > s.ExpiresAt {
		return nil
	}
	return &s
}

func saveSession(s *session) error {
	p, err := configFile()
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(p), 0o700); err != nil {
		return err
	}
	raw, _ := json.MarshalIndent(s, "", "  ")
	return os.WriteFile(p, raw, 0o600)
}

// citadelBase turns "citadel.example.com" or "https://citadel.example.com/" into an origin.
func citadelBase(raw string) (string, error) {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return "", errors.New("give the address of your Citadel, e.g. lvs-installer login citadel.example.com")
	}
	if !strings.Contains(raw, "://") {
		if localURL("http://" + raw) { // a development Citadel on this computer
			raw = "http://" + raw
		} else {
			raw = "https://" + raw
		}
	}
	u, err := url.Parse(raw)
	if err != nil || u.Host == "" {
		return "", fmt.Errorf("%q is not a web address", raw)
	}
	if u.Scheme != "https" && !(u.Scheme == "http" && localURL(raw)) {
		return "", errors.New("Citadel must be reached over HTTPS (plain HTTP only for localhost)")
	}
	return u.Scheme + "://" + u.Host, nil
}

func clientName() string {
	host, _ := os.Hostname()
	return fmt.Sprintf("lvs-installer %s (%s/%s, %s)", version, runtime.GOOS, runtime.GOARCH, host)
}

func postJSON(u string, body any, out any) (int, error) {
	raw, _ := json.Marshal(body)
	resp, err := apiClient.Post(u, "application/json", strings.NewReader(string(raw)))
	if err != nil {
		return 0, err
	}
	defer resp.Body.Close()
	data, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if out != nil {
		_ = json.Unmarshal(data, out)
	}
	return resp.StatusCode, nil
}

// hyperlink makes text a link in terminals that know OSC 8 (most current ones); others
// show the text as it is.
func hyperlink(url, text string) string {
	return "\x1b]8;;" + url + "\x1b\\" + text + "\x1b]8;;\x1b\\"
}

// link is a sign-in in progress.
type link struct {
	UserCode    string `json:"user_code"`
	DeviceCode  string `json:"device_code"`
	URI         string `json:"verification_uri"`
	URIComplete string `json:"verification_uri_complete"`
	ExpiresIn   int    `json:"expires_in"`
	Interval    int    `json:"interval"`
}

func startLink(base string) (*link, error) {
	var l link
	code, err := postJSON(base+"/api/installer/link", map[string]string{"client": clientName()}, &l)
	if err != nil {
		return nil, fmt.Errorf("cannot reach %s: %w", base, err)
	}
	switch {
	case code == 429:
		return nil, errors.New("too many sign-ins waiting from this computer: wait 10 minutes")
	case code == 404:
		return nil, fmt.Errorf("%s does not offer installer sign-in: it needs LVS Citadel 0.6 or later", base)
	case code != 200 || l.UserCode == "":
		return nil, fmt.Errorf("%s answered HTTP %d", base, code)
	}
	if l.Interval <= 0 {
		l.Interval = 3
	}
	return &l, nil
}

// pollInterval is replaced in tests.
var pollInterval = func(l *link) time.Duration { return time.Duration(l.Interval) * time.Second }

// wait polls until the code is allowed, refused or expired.
func (l *link) wait(base string) (*session, error) {
	return l.waitContext(context.Background(), base)
}

// waitContext is wait that gives up when ctx ends (the GUI's Indietro).
func (l *link) waitContext(ctx context.Context, base string) (*session, error) {
	deadline := time.Now().Add(time.Duration(l.ExpiresIn+5) * time.Second)
	for time.Now().Before(deadline) {
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-time.After(pollInterval(l)):
		}
		var r struct {
			Token     string `json:"token"`
			User      string `json:"user"`
			Instance  string `json:"instance"`
			ExpiresAt int64  `json:"expires_at"`
			Error     string `json:"error"`
		}
		code, err := postJSON(base+"/api/installer/token", map[string]string{"device_code": l.DeviceCode}, &r)
		if err != nil {
			continue // a network hiccup: try again until the code expires
		}
		switch {
		case code == 200 && r.Token != "":
			return &session{URL: base, Token: r.Token, User: r.User, Instance: r.Instance, ExpiresAt: r.ExpiresAt}, nil
		case r.Error == "denied":
			return nil, errors.New("the sign-in was refused on Citadel")
		case r.Error == "expired":
			return nil, errors.New("the code expired: run the command again")
		}
	}
	return nil, errors.New("the code expired: run the command again")
}

// signIn runs the whole sign-in on the terminal and saves the result.
func signIn(rawURL string) (*session, error) {
	base, err := citadelBase(rawURL)
	if err != nil {
		return nil, err
	}
	l, err := startLink(base)
	if err != nil {
		return nil, err
	}
	fmt.Printf("\nOn a phone or computer, open\n\n    %s\n\nsign in if asked, and enter the code\n\n    %s\n\n",
		hyperlink(l.URIComplete, l.URI), l.UserCode)
	fmt.Printf("Waiting (the code is valid for %d minutes)…\n", l.ExpiresIn/60)
	s, err := l.wait(base)
	if err != nil {
		return nil, err
	}
	if err := saveSession(s); err != nil {
		return nil, err
	}
	fmt.Printf("Signed in to %s as %s.\n", s.Instance, s.User)
	return s, nil
}

func cmdLogin(args []string) error {
	fs := flag.NewFlagSet("login", flag.ContinueOnError)
	if err := fs.Parse(reorder(args)); err != nil {
		return err
	}
	if fs.NArg() != 1 {
		return errors.New("usage: lvs-installer login CITADEL-ADDRESS")
	}
	_, err := signIn(fs.Arg(0))
	return err
}

// logoutSession ends the token on Citadel (when it answers) and forgets it here.
func logoutSession(s *session) error {
	if s != nil {
		if req, err := http.NewRequest("POST", s.URL+"/api/installer/logout", nil); err == nil {
			req.Header.Set("Authorization", "Bearer "+s.Token)
			if resp, err := apiClient.Do(req); err == nil {
				resp.Body.Close()
			}
		}
	}
	p, err := configFile()
	if err != nil {
		return err
	}
	if err := os.Remove(p); err != nil && !os.IsNotExist(err) {
		return err
	}
	return nil
}

func cmdLogout([]string) error {
	if err := logoutSession(loadSession()); err != nil {
		return err
	}
	fmt.Println("Signed out.")
	return nil
}

func (s *session) get(c *http.Client, path string, header map[string]string) (*http.Response, error) {
	req, err := http.NewRequest("GET", s.URL+path, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+s.Token)
	for k, v := range header {
		req.Header.Set(k, v)
	}
	resp, err := c.Do(req)
	if err != nil {
		return nil, fmt.Errorf("cannot reach %s: %w", s.URL, err)
	}
	if resp.StatusCode == 401 {
		resp.Body.Close()
		return nil, fmt.Errorf("the sign-in to %s has ended: run lvs-installer login %s", s.URL, s.URL)
	}
	return resp, nil
}

func (s *session) images() ([]remoteLicense, error) {
	resp, err := s.get(apiClient, "/api/installer/images", nil)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return nil, fmt.Errorf("%s answered HTTP %d", s.URL, resp.StatusCode)
	}
	var r struct {
		Licenses []remoteLicense `json:"licenses"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&r); err != nil {
		return nil, err
	}
	return r.Licenses, nil
}

func (s *session) find(license string) (*remoteLicense, error) {
	list, err := s.images()
	if err != nil {
		return nil, err
	}
	for i := range list {
		if list[i].License == license {
			if list[i].Base == nil {
				return nil, fmt.Errorf("license %s: the base archive of release %s is not on Citadel any more", license,
					list[i].Image.Release)
			}
			return &list[i], nil
		}
	}
	return nil, fmt.Errorf("license %s has no finished image on %s: build one from its page", license, s.URL)
}

func fileSHA256(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

// download fetches one archive into dir, resuming a partial file; returns its path.
func (s *session) download(img remoteImage, dir, label string, rep Reporter) (string, error) {
	return s.downloadTry(img, dir, label, reporterOr(rep), true)
}

func (s *session) downloadTry(img remoteImage, dir, label string, rep Reporter, retry bool) (string, error) {
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return "", err
	}
	name := filepath.Base(filepath.FromSlash(img.File))
	if name == "" || name == "." || name == string(filepath.Separator) {
		name = fmt.Sprintf("build-%d.lvsimg", img.ID)
	}
	dest := filepath.Join(dir, name)
	if st, err := os.Stat(dest); err == nil && (img.Bytes == 0 || st.Size() == img.Bytes) {
		rep.Progress("download "+label, img.Bytes, img.Bytes)
		return dest, nil
	}
	part := dest + ".part"
	var have int64
	if st, err := os.Stat(part); err == nil {
		have = st.Size()
	}
	if img.Bytes > 0 && have == img.Bytes { // fully downloaded before: only the check is left
		return dest, finishDownload(part, dest, img, label)
	}
	if img.Bytes > 0 && have > img.Bytes {
		_ = os.Remove(part)
		have = 0
	}
	header := map[string]string{}
	if have > 0 {
		header["Range"] = fmt.Sprintf("bytes=%d-", have)
	}
	resp, err := s.get(fileClient, fmt.Sprintf("/api/installer/builds/%d", img.ID), header)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()
	flags := os.O_CREATE | os.O_WRONLY
	switch resp.StatusCode {
	case 206:
		flags |= os.O_APPEND
	case 200:
		flags |= os.O_TRUNC
		have = 0
	case 416: // the partial file is not a prefix of this archive: start over
		_ = os.Remove(part)
		if retry {
			return s.downloadTry(img, dir, label, rep, false)
		}
		return "", fmt.Errorf("%s: Citadel refused the download range", label)
	case 404:
		return "", fmt.Errorf("%s: no longer on Citadel (removed by a cleanup?)", label)
	default:
		return "", fmt.Errorf("%s: Citadel answered HTTP %d", label, resp.StatusCode)
	}
	f, err := os.OpenFile(part, flags, 0o644)
	if err != nil {
		return "", err
	}
	total := img.Bytes
	if total == 0 {
		total = have + resp.ContentLength
	}
	show := func(done, total int64) { rep.Progress("download "+label, done, total) }
	done := have
	buf := make([]byte, 1<<20)
	for {
		n, rerr := resp.Body.Read(buf)
		if n > 0 {
			if _, werr := f.Write(buf[:n]); werr != nil {
				f.Close()
				return "", werr
			}
			done += int64(n)
			show(done, total)
		}
		if rerr == io.EOF {
			break
		}
		if rerr != nil {
			f.Close()
			return "", fmt.Errorf("%s: download interrupted (%v): run the command again to resume", label, rerr)
		}
	}
	if err := f.Close(); err != nil {
		return "", err
	}
	if img.Bytes > 0 && done != img.Bytes {
		return "", fmt.Errorf("%s: got %d of %d bytes: run the command again to resume", label, done, img.Bytes)
	}
	return dest, finishDownload(part, dest, img, label)
}

// finishDownload checks a complete download against Citadel's SHA-256 and puts it in place.
func finishDownload(part, dest string, img remoteImage, label string) error {
	if img.SHA256 != "" {
		sum, err := fileSHA256(part)
		if err != nil {
			return err
		}
		if sum != img.SHA256 {
			_ = os.Remove(part)
			return fmt.Errorf("%s: the download is damaged (SHA-256 differs): run the command again", label)
		}
	}
	return os.Rename(part, dest)
}

// fetch downloads the image of a license and its base archive; returns (base, device) paths.
func (s *session) fetch(license, dir string, rep Reporter) (string, string, error) {
	lic, err := s.find(license)
	if err != nil {
		return "", "", err
	}
	if lic.Revoked {
		fmt.Printf("Note: license %s is revoked on Citadel.\n", license)
	}
	if dir == "" {
		if dir, err = cacheDir(s.URL); err != nil {
			return "", "", err
		}
	}
	base, err := s.download(*lic.Base, dir, "base "+lic.Base.Release, rep)
	if err != nil {
		return "", "", err
	}
	dev, err := s.download(lic.Image, dir, fmt.Sprintf("license %s image %d", license, lic.Image.ID), rep)
	if err != nil {
		return "", "", err
	}
	return base, dev, nil
}

func requireSession() (*session, error) {
	s := loadSession()
	if s == nil {
		return nil, errors.New("not signed in to Citadel: run lvs-installer login CITADEL-ADDRESS")
	}
	return s, nil
}

func cmdImages([]string) error {
	s, err := requireSession()
	if err != nil {
		return err
	}
	list, err := s.images()
	if err != nil {
		return err
	}
	fmt.Printf("%s (%s), signed in as %s\n\n", s.Instance, s.URL, s.User)
	if len(list) == 0 {
		fmt.Println("No finished images yet: build one from a license's page.")
		return nil
	}
	sort.Slice(list, func(i, j int) bool { return list[i].License < list[j].License })
	for _, l := range list {
		note := ""
		if l.Revoked {
			note = "  (revoked)"
		}
		size := l.Image.Bytes
		if l.Base != nil {
			size += l.Base.Bytes
		}
		fmt.Printf("  %s  %-24s image %-5d release %-12s %s%s\n", l.License, trim(l.Label, 24), l.Image.ID,
			l.Image.Release, human(size), note)
	}
	fmt.Println("\nlvs-installer download --license NNNN   or   lvs-installer flash --license NNNN")
	return nil
}

func cmdDownload(args []string) error {
	fs := flag.NewFlagSet("download", flag.ContinueOnError)
	license := fs.String("license", "", "license number (e.g. 0001)")
	dir := fs.String("dir", "", "folder for the archives (default: the download cache)")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if *license == "" {
		return errors.New("--license is required (lvs-installer images lists them)")
	}
	s, err := requireSession()
	if err != nil {
		return err
	}
	base, dev, err := s.fetch(normLicense(*license), *dir, nil)
	if err != nil {
		return err
	}
	fmt.Printf("\nBase    %s\nDevice  %s\n", base, dev)
	return nil
}

func normLicense(s string) string {
	s = strings.TrimSpace(s)
	for len(s) < 4 {
		s = "0" + s
	}
	return s
}

func trim(s string, n int) string {
	r := []rune(s)
	if len(r) > n {
		return string(r[:n-1]) + "…"
	}
	return s
}

func human(b int64) string {
	switch {
	case b >= 1e9:
		return fmt.Sprintf("%.1f GB", float64(b)/1e9)
	case b >= 1e6:
		return fmt.Sprintf("%.0f MB", float64(b)/1e6)
	default:
		return fmt.Sprintf("%d KB", b/1000)
	}
}

// reorder puts flags before positional arguments, so "login URL --flag" works too.
func reorder(args []string) []string {
	var flags, rest []string
	for _, a := range args {
		if strings.HasPrefix(a, "-") {
			flags = append(flags, a)
		} else {
			rest = append(rest, a)
		}
	}
	return append(flags, rest...)
}

// activation is what the last screen shows: the QR and typed code of a license, or that its
// tablet is already activated (a new code is then issued on request).
type activation struct {
	License     string            `json:"license"`
	Activated   bool              `json:"activated"`
	ActivatedAt int64             `json:"activated_at"` // Citadel's clock; 0 = never (or Citadel 0.6.0)
	Device      map[string]string `json:"device"`       // model, serial of the tablet that used it
	Revoked     bool              `json:"revoked"`
	Code        string            `json:"code"`
	QRText      string            `json:"qr_text"`
	QRSVG       string            `json:"qr_svg"`
}

func (s *session) activation(license string, renew bool) (*activation, error) {
	return s.activationWait(context.Background(), license, renew, 0, 0)
}

// waitClient: for answers Citadel holds open until something happens (up to 30 s).
var waitClient = &http.Client{Timeout: 45 * time.Second}

// activationWait with wait > 0 asks Citadel to answer only once the license has been activated
// after since (its activated_at as last seen), or after wait seconds. Citadel 0.6.0 answers at once.
func (s *session) activationWait(ctx context.Context, license string, renew bool, wait int, since int64) (*activation, error) {
	method := "GET"
	if renew {
		method = "POST"
	}
	u := s.URL + "/api/installer/licenses/" + url.PathEscape(license) + "/activation"
	client := apiClient
	if wait > 0 {
		u += fmt.Sprintf("?wait=%d&since=%d", wait, since)
		client = waitClient
	}
	req, err := http.NewRequestWithContext(ctx, method, u, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+s.Token)
	resp, err := client.Do(req)
	if err != nil {
		return nil, fmt.Errorf("cannot reach %s: %w", s.URL, err)
	}
	defer resp.Body.Close()
	switch resp.StatusCode {
	case 200:
	case 401:
		return nil, fmt.Errorf("the sign-in to %s has ended: sign in again", s.URL)
	case 404:
		return nil, fmt.Errorf("license %s is not on %s (or this Citadel is older than 0.6)", license, s.URL)
	case 409:
		return nil, fmt.Errorf("license %s is revoked: it gets no activation code", license)
	default:
		return nil, fmt.Errorf("%s answered HTTP %d", s.URL, resp.StatusCode)
	}
	var a activation
	if err := json.NewDecoder(resp.Body).Decode(&a); err != nil {
		return nil, err
	}
	return &a, nil
}
