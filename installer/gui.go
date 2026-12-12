//go:build gui

package main

// The graphical installer (Wails): the same steps as the TUI, drawn by the page in frontend/.
// Exported methods of App are called from JavaScript (window.go.main.App.*); long work
// reports through events: "progress", "phase", "output", "tablet", "signin", "done", "drop".

import (
	"context"
	"embed"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"

	"github.com/wailsapp/wails/v2"
	"github.com/wailsapp/wails/v2/pkg/options"
	"github.com/wailsapp/wails/v2/pkg/options/assetserver"
	wr "github.com/wailsapp/wails/v2/pkg/runtime"
)

//go:embed all:frontend
var frontendFS embed.FS

// guiUsable: built with the GUI, a display to draw on, and not run as root (the tablet's
// USB access comes from a udev rule, not from running the whole installer as root).
func guiUsable() bool {
	if runtime.GOOS == "linux" && os.Getenv("DISPLAY") == "" && os.Getenv("WAYLAND_DISPLAY") == "" {
		return false
	}
	return runtime.GOOS == "windows" || os.Geteuid() != 0
}

func runGUI(c *common) error {
	assets, err := fs.Sub(frontendFS, "frontend")
	if err != nil {
		return err
	}
	app := &App{c: c}
	scale := c.scale
	if scale <= 0 {
		scale = 1
	}
	px := func(n float64) int { return int(n*scale + 0.5) }
	return wails.Run(&options.App{
		Title:            "LVS Installer",
		Width:            px(1100),
		Height:           px(740),
		MinWidth:         px(920),
		MinHeight:        px(620),
		BackgroundColour: &options.RGBA{R: 16, G: 16, B: 18, A: 255},
		AssetServer:      &assetserver.Options{Assets: assets},
		OnStartup:        app.startup,
		OnShutdown:       app.shutdown,
		DragAndDrop:      &options.DragAndDrop{EnableFileDrop: true, DisableWebViewDrop: true},
		Bind:             []any{app},
	})
}

type App struct {
	ctx context.Context
	c   *common

	mu         sync.Mutex
	extraDirs  []string // folders of files the user picked or dropped
	signCancel context.CancelFunc
	base, dev  *Archive
	row        imageRow
	fb         Fastboot
	watch      context.CancelFunc
	work       context.CancelFunc
	actWatch   context.CancelFunc
}

func (a *App) startup(ctx context.Context) {
	a.ctx = ctx
	a.fitScreen()
	wr.OnFileDrop(ctx, func(_, _ int, paths []string) { wr.EventsEmit(ctx, "drop", paths) })
}

func (a *App) shutdown(context.Context) {
	a.mu.Lock()
	defer a.mu.Unlock()
	for _, cancel := range []context.CancelFunc{a.signCancel, a.watch, a.work, a.actWatch} {
		if cancel != nil {
			cancel()
		}
	}
	a.closeArchives()
}

func (a *App) closeArchives() {
	if a.base != nil {
		a.base.Close()
	}
	if a.dev != nil {
		a.dev.Close()
	}
	a.base, a.dev = nil, nil
}

// --- reporting ---------------------------------------------------------------------------

type guiReporter struct {
	ctx  context.Context
	dev  *Archive
	rec  *installRecord
	mu   sync.Mutex
	last time.Time
}

func (r *guiReporter) Phase(label string) {
	if r.rec != nil {
		r.rec.add("== " + label)
	}
	wr.EventsEmit(r.ctx, "phase", map[string]string{"label": label, "step": stepOf(label, r.dev)})
}

func (r *guiReporter) Output(line string) {
	if r.rec != nil {
		r.rec.add(line)
	}
	wr.EventsEmit(r.ctx, "output", line)
}

func (r *guiReporter) Progress(label string, done, total int64) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if time.Since(r.last) < 100*time.Millisecond && done != total {
		return
	}
	r.last = time.Now()
	wr.EventsEmit(r.ctx, "progress", map[string]any{"label": label, "done": done, "total": total})
}

// --- general -----------------------------------------------------------------------------

type sessionInfo struct {
	User      string `json:"user"`
	Instance  string `json:"instance"`
	URL       string `json:"url"`
	Host      string `json:"host"`
	ExpiresAt int64  `json:"expires_at"`
	LinkedAt  int64  `json:"linked_at"`
}

// fitScreen: with a large --scale the window may not fit; keep it within the screen.
func (a *App) fitScreen() {
	if a.c.scale <= 1 {
		return
	}
	screens, err := wr.ScreenGetAll(a.ctx)
	if err != nil {
		return
	}
	for _, sc := range screens {
		if !sc.IsCurrent && len(screens) > 1 {
			continue
		}
		maxW, maxH := sc.Size.Width, sc.Size.Height*95/100 // leave room for a panel
		w, h := wr.WindowGetSize(a.ctx)
		if maxW <= 0 || maxH <= 0 || (w <= maxW && h <= maxH) {
			return
		}
		wr.WindowSetMinSize(a.ctx, min(w, maxW), min(h, maxH))
		wr.WindowSetSize(a.ctx, min(w, maxW), min(h, maxH))
		wr.WindowCenter(a.ctx)
		return
	}
}

type appInfo struct {
	Scale      float64      `json:"scale"`
	Version    string       `json:"version"`
	OS         string       `json:"os"`
	Session    *sessionInfo `json:"session"`
	Prefs      prefs        `json:"prefs"`
	PTVersion  string       `json:"pt_version"`
	SystemLang string       `json:"system_lang"`
}

func (a *App) Info() appInfo {
	info := appInfo{Scale: a.c.scale, Version: version, OS: osName(), Prefs: loadPrefs(), PTVersion: ptVersion, SystemLang: systemLang()}
	if s := loadSession(); s != nil {
		info.Session = &sessionInfo{User: s.User, Instance: s.Instance, URL: s.URL, Host: hostOf(s.URL),
			ExpiresAt: s.ExpiresAt, LinkedAt: sessionTime()}
	}
	return info
}

func osName() string {
	arch := map[string]string{"amd64": "x86_64", "arm64": "arm64"}[runtime.GOARCH]
	if arch == "" {
		arch = runtime.GOARCH
	}
	name := map[string]string{"linux": "Linux", "windows": "Windows", "darwin": "macOS"}[runtime.GOOS]
	if name == "" {
		name = runtime.GOOS
	}
	return name + " " + arch
}

func systemLang() string {
	for _, k := range []string{"LC_ALL", "LC_MESSAGES", "LANG"} {
		if v := os.Getenv(k); v != "" {
			return strings.ToLower(v[:min(2, len(v))])
		}
	}
	return ""
}

// sessionTime is when the sign-in was saved (citadel.json's time), 0 when unknown.
func sessionTime() int64 {
	if p, err := configFile(); err == nil {
		if st, err := os.Stat(p); err == nil {
			return st.ModTime().Unix()
		}
	}
	return 0
}

func (a *App) SetPrefs(p prefs) error { return savePrefs(p) }

// OpenURL opens a link in the default browser; only ever called from a click.
func (a *App) OpenURL(u string) error {
	if !strings.HasPrefix(u, "https://") && !strings.HasPrefix(u, "http://") {
		return errors.New("not a web address")
	}
	wr.BrowserOpenURL(a.ctx, u)
	return nil
}

func (a *App) CopyText(text string) error { return wr.ClipboardSetText(a.ctx, text) }

// OpenFolder shows a folder in the system's file manager (from a click).
func (a *App) OpenFolder(dir string) error {
	var cmd *exec.Cmd
	switch runtime.GOOS {
	case "windows":
		cmd = exec.Command("explorer", dir)
	case "darwin":
		cmd = exec.Command("open", dir)
	default:
		cmd = exec.Command("xdg-open", dir)
	}
	return cmd.Start()
}

// --- Citadel -----------------------------------------------------------------------------

// CheckCitadel normalizes an address and checks that a Citadel answers there.
func (a *App) CheckCitadel(addr string) (map[string]any, error) { return checkCitadel(addr) }

// SignIn starts a sign-in; the result arrives as the "signin" event.
func (a *App) SignIn(addr string) (*link, error) {
	base, err := citadelBase(addr)
	if err != nil {
		return nil, err
	}
	l, err := startLink(base)
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithCancel(a.ctx)
	a.mu.Lock()
	if a.signCancel != nil {
		a.signCancel()
	}
	a.signCancel = cancel
	a.mu.Unlock()
	go func() {
		s, err := l.waitContext(ctx, base)
		if errors.Is(err, context.Canceled) {
			return
		}
		if err == nil {
			err = saveSession(s)
		}
		if err != nil {
			wr.EventsEmit(a.ctx, "signin", map[string]any{"error": err.Error()})
			return
		}
		wr.EventsEmit(a.ctx, "signin", map[string]any{"ok": true})
	}()
	return l, nil
}

func (a *App) CancelSignIn() {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.signCancel != nil {
		a.signCancel()
		a.signCancel = nil
	}
}

func (a *App) SignOut() error { return logoutSession(loadSession()) }

// --- images ------------------------------------------------------------------------------

type imageList struct {
	Rows  []imageRow `json:"rows"`
	Note  string     `json:"note"`  // Citadel could not be asked
	Where string     `json:"where"` // the current folder, for the local list's subtitle
}

// Images: Citadel's licenses and local archives (signed in), or local archives only.
func (a *App) Images(fromCitadel bool) imageList {
	var s *session
	if fromCitadel {
		s = loadSession()
	}
	a.mu.Lock()
	dirs := append([]string(nil), a.extraDirs...)
	a.mu.Unlock()
	rows, err := listImageRows(s, dirs)
	out := imageList{Rows: rows}
	if err != nil {
		out.Note = err.Error()
	}
	if !fromCitadel {
		// signed out, local list: only what is really on this computer
		kept := out.Rows[:0]
		for _, r := range out.Rows {
			if r.Device != "" {
				kept = append(kept, r)
			}
		}
		out.Rows = kept
	}
	if wd, err := os.Getwd(); err == nil {
		out.Where = wd
	}
	return out
}

// AddFiles makes the folders of picked or dropped archives part of the search.
func (a *App) AddFiles(paths []string) error {
	for _, p := range paths {
		if !strings.HasSuffix(strings.ToLower(p), ".lvsimg") {
			return fmt.Errorf("%s is not an .lvsimg file", filepath.Base(p))
		}
		ar, err := OpenArchive(p)
		if err != nil {
			return fmt.Errorf("%s: %w", filepath.Base(p), err)
		}
		ar.Close()
		a.mu.Lock()
		dir := filepath.Dir(p)
		found := false
		for _, d := range a.extraDirs {
			found = found || d == dir
		}
		if !found {
			a.extraDirs = append(a.extraDirs, dir)
		}
		a.mu.Unlock()
	}
	return nil
}

func (a *App) ChooseFile() (string, error) {
	return wr.OpenFileDialog(a.ctx, wr.OpenDialogOptions{Title: "LVS image",
		Filters: []wr.FileFilter{{DisplayName: "LVS image (*.lvsimg)", Pattern: "*.lvsimg"}}})
}

type summary struct {
	Row        imageRow         `json:"row"`
	CitadelURL string           `json:"citadel_url"`
	Variant    string           `json:"variant"`
	Product    string           `json:"product"`
	Steps      []string         `json:"steps_update"`
	StepsNew   []string         `json:"steps_new"`
	Weights    map[string]int64 `json:"weights"` // bytes behind each step, for one overall percentage
}

func stepWeights(base, dev *Archive) map[string]int64 {
	w := map[string]int64{}
	var all int64
	for _, p := range base.Manifest.Partitions {
		w["flash:"+p.Name] = p.Bytes
		all += p.Bytes
	}
	if dev != nil {
		w["delta"] = dev.Manifest.Delta.Bytes
		all += dev.Manifest.Delta.Bytes
	}
	w["check"] = all / 3 // reading is faster than USB
	w["erase"] = all/50 + 1
	w["reboot"] = all/100 + 1
	return w
}

// Prepare downloads the license's archives when needed (progress events), opens and checks
// them; the next steps work on them.
func (a *App) Prepare(license string, fromCitadel bool) (*summary, error) {
	list := a.Images(fromCitadel)
	var row *imageRow
	for i := range list.Rows {
		if list.Rows[i].License == license {
			row = &list.Rows[i]
		}
	}
	if row == nil {
		return nil, fmt.Errorf("license %s is not in the list any more", license)
	}
	if row.Revoked {
		return nil, fmt.Errorf("license %s is revoked on Citadel", license)
	}
	basePath, devPath := row.Base, row.Device
	if !row.Local {
		s := loadSession()
		if !fromCitadel || s == nil {
			return nil, fmt.Errorf("the base archive of release %s is not on this computer", row.Release)
		}
		var err error
		if basePath, devPath, err = s.fetch(license, "", &guiReporter{ctx: a.ctx}); err != nil {
			return nil, err
		}
	}
	base, err := OpenArchive(basePath)
	if err != nil {
		return nil, err
	}
	dev, err := OpenArchive(devPath)
	if err != nil {
		base.Close()
		return nil, err
	}
	if err := Pair(base, dev); err != nil {
		base.Close()
		dev.Close()
		return nil, err
	}
	if w := UnreachableCitadel(dev.Manifest); w != "" && !a.c.allowLocal {
		base.Close()
		dev.Close()
		return nil, errors.New(w + " (start the installer with --allow-local-url to write it anyway)")
	}
	a.mu.Lock()
	a.closeArchives()
	a.base, a.dev = base, dev
	r := *row
	r.Device, r.Base, r.Local, r.Sentinel = devPath, basePath, true, dev.Manifest.Sentinel
	a.row = r
	a.mu.Unlock()
	return &summary{Row: r, CitadelURL: dev.Manifest.CitadelURL, Variant: dev.Manifest.Variant,
		Product: base.Manifest.Product, Steps: Steps(base, dev, "update"), StepsNew: Steps(base, dev, "new"),
		Weights: stepWeights(base, dev)}, nil
}

// --- tablet and writing ------------------------------------------------------------------

func (a *App) fastboot() (Fastboot, error) {
	bin, err := findTool("fastboot", a.c.fastboot)
	return Fastboot{Bin: bin}, err
}

// WatchTablet looks for the tablet every second and sends "tablet" events until stopped.
func (a *App) WatchTablet() error {
	a.mu.Lock()
	base := a.base
	if a.watch != nil {
		a.watch()
	}
	ctx, cancel := context.WithCancel(a.ctx)
	a.watch = cancel
	a.mu.Unlock()
	if base == nil {
		return errors.New("no image chosen")
	}
	fb, err := a.fastboot()
	if err != nil {
		return err
	}
	go func() {
		for {
			wr.EventsEmit(a.ctx, "tablet", Inspect(fb, a.c.serial, base))
			select {
			case <-ctx.Done():
				return
			case <-time.After(time.Second):
			}
		}
	}()
	return nil
}

func (a *App) StopWatch() {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.watch != nil {
		a.watch()
		a.watch = nil
	}
}

// Write checks the tablet once more and writes it; "done" reports the end.
func (a *App) Write(mode string) error {
	if mode != "update" && mode != "new" {
		return errors.New("unknown mode")
	}
	a.StopWatch()
	a.mu.Lock()
	base, dev, row := a.base, a.dev, a.row
	a.mu.Unlock()
	if base == nil {
		return errors.New("no image chosen")
	}
	fb, err := a.fastboot()
	if err != nil {
		return err
	}
	tab, err := Preflight(&fb, a.c.serial, base, nil)
	if err != nil {
		return err
	}
	ctx, cancel := context.WithCancel(a.ctx)
	a.mu.Lock()
	a.work = cancel
	a.mu.Unlock()
	rec := newRecord(tab.Serial, row.License, row.Image, mode)
	rep := &guiReporter{ctx: a.ctx, dev: dev, rec: rec}
	go func() {
		err := Write(ctx, fb, base, dev, mode, loadPrefs().Workdir, nil, rep)
		stopped := errors.Is(err, context.Canceled)
		rec.finish(err, stopped)
		done := map[string]any{"ok": err == nil, "stopped": stopped, "seconds": rec.Seconds, "serial": tab.Serial,
			"record": rec.ID}
		if err != nil && !stopped {
			done["error"] = err.Error()
		}
		a.mu.Lock()
		a.work = nil
		a.mu.Unlock()
		wr.EventsEmit(a.ctx, "done", done)
	}()
	return nil
}

func (a *App) Stop() {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.work != nil {
		a.work()
	}
}

// Activation is the license's QR and code from Citadel (renew: issue a new code).
func (a *App) Activation(license string, renew bool) (*activation, error) {
	s := loadSession()
	if s == nil {
		return nil, errors.New("not signed in to Citadel")
	}
	return s.activation(license, renew)
}

// WatchActivation keeps a request open on Citadel until the tablet uses the license: since is
// the license's activated_at as shown (0 = never activated), code the activation code shown.
// Emits "activation" with the new state when the license gets activated (activated: true) or
// its code changes (a new one was made, here or on Citadel). Stops by itself after activating.
func (a *App) WatchActivation(license string, since int64, code string) {
	a.StopActivation()
	ctx, cancel := context.WithCancel(a.ctx)
	a.mu.Lock()
	a.actWatch = cancel
	a.mu.Unlock()
	go func() {
		defer cancel()
		fails := 0
		for ctx.Err() == nil {
			s := loadSession()
			if s == nil {
				return
			}
			start := time.Now()
			act, err := s.activationWait(ctx, license, false, 25, since)
			if ctx.Err() != nil {
				return
			}
			if err != nil {
				fails++
				sleepCtx(ctx, time.Duration(min(30, 2*fails))*time.Second)
				continue
			}
			fails = 0
			// Citadel 0.6.0 has no activated_at: there the code shown being used up tells it
			activated := act.ActivatedAt > since ||
				(act.ActivatedAt == 0 && code != "" && act.Code == "" && act.Activated)
			if activated || act.Code != code {
				wr.EventsEmit(a.ctx, "activation", map[string]any{"activated": activated, "state": act})
				if activated {
					return
				}
				code = act.Code
			}
			if time.Since(start) < time.Second { // a Citadel that does not wait: ask every 2 s
				sleepCtx(ctx, 2*time.Second)
			}
		}
	}()
}

func (a *App) StopActivation() {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.actWatch != nil {
		a.actWatch()
		a.actWatch = nil
	}
}

func sleepCtx(ctx context.Context, d time.Duration) {
	select {
	case <-ctx.Done():
	case <-time.After(d):
	}
}

// --- settings ----------------------------------------------------------------------------

func (a *App) Cache() cacheInfo { return cacheStatus() }

func (a *App) RemoveCache(paths []string) (int64, error) { return removeCached(paths) }

func (a *App) ChooseFolder() (string, error) {
	return wr.OpenDirectoryDialog(a.ctx, wr.OpenDialogOptions{Title: "Work folder"})
}

func (a *App) ChooseFastboot() (string, error) {
	return wr.OpenFileDialog(a.ctx, wr.OpenDialogOptions{Title: "fastboot"})
}

func (a *App) FastbootInfo() fastbootInfo { return fastbootStatus(a.c.fastboot) }

func (a *App) DownloadPlatformTools() (string, error) {
	return installPlatformTools(a.ctx, &guiReporter{ctx: a.ctx})
}

// Diagnostics checks what writing a tablet needs on this computer.
func (a *App) Diagnostics() []diagRow { return diagnostics(a.c.fastboot) }

// InstallUdevRule asks for the administrator password (polkit) and installs the udev rule
// that lets this user reach the tablet in fastboot mode (Linux).
func (a *App) InstallUdevRule() error { return installUdevRuleAsAdmin() }

func (a *App) History() []*installRecord { return listHistory() }

func (a *App) HistoryRecord(id string) (*installRecord, error) { return loadRecord(id) }
