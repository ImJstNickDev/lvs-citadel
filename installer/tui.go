package main

// The interactive installer in the terminal (lvs-installer --tui): choose the image (found
// here or downloaded from Citadel after signing in with a code), the mode, wait for the
// tablet in fastboot mode, confirm, and watch it being written.

import (
	"context"
	"errors"
	"fmt"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/charmbracelet/bubbles/progress"
	"github.com/charmbracelet/bubbles/spinner"
	"github.com/charmbracelet/bubbles/textinput"
	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/lipgloss"
)

var (
	cRed    = lipgloss.Color("#e6120c")
	cRed2   = lipgloss.Color("#ff4a3d")
	cText   = lipgloss.Color("#ededef")
	cMuted  = lipgloss.Color("#93939b")
	cFaint  = lipgloss.Color("#5d5d66")
	cOk     = lipgloss.Color("#3fb950")
	cWarn   = lipgloss.Color("#e3b341")
	cLine   = lipgloss.Color("#313137")
	sTitle  = lipgloss.NewStyle().Foreground(cText).Bold(true)
	sMuted  = lipgloss.NewStyle().Foreground(cMuted)
	sFaint  = lipgloss.NewStyle().Foreground(cFaint)
	sOk     = lipgloss.NewStyle().Foreground(cOk)
	sWarn   = lipgloss.NewStyle().Foreground(cWarn)
	sErr    = lipgloss.NewStyle().Foreground(cRed2).Bold(true)
	sBrand  = lipgloss.NewStyle().Foreground(cRed).Bold(true)
	sSel    = lipgloss.NewStyle().Foreground(cText).Bold(true)
	sCode   = lipgloss.NewStyle().Foreground(cText).Bold(true).Padding(0, 2).Border(lipgloss.RoundedBorder()).BorderForeground(cRed)
	sCard   = lipgloss.NewStyle().Border(lipgloss.RoundedBorder()).BorderForeground(cLine).Padding(0, 1)
	sDanger = lipgloss.NewStyle().Border(lipgloss.RoundedBorder()).BorderForeground(cRed).Padding(0, 1)
)

type screen int

const (
	scChoose screen = iota
	scAddress
	scCode
	scDownload
	scMode
	scTablet
	scConfirm
	scWork
	scDone
)

type choiceKind int

const (
	chLocal choiceKind = iota
	chRemote
	chLogin
	chLogout
)

type choice struct {
	kind          choiceKind
	license       string
	title, detail string
	device, base  string // local paths (chLocal)
}

// messages
type (
	choicesMsg struct {
		sess    *session
		choices []choice
		note    string
	}
	linkMsg struct {
		l   *link
		err error
	}
	signedMsg struct {
		s   *session
		err error
	}
	readyMsg struct { // archives open and paired
		base, dev *Archive
		err       error
	}
	devicesMsg struct {
		tab *Tablet
		n   int
		err error
	}
	phaseMsg  string
	outputMsg string
	progMsg   struct {
		label       string
		done, total int64
	}
	workDoneMsg struct{ err error }
	tickMsg     time.Time
)

type tuiModel struct {
	c       *common
	w, h    int
	sc      screen
	sess    *session
	choices []choice
	cursor  int
	loading bool
	note    string

	input textinput.Model
	link  *link
	err   error // shown on the current screen

	picked    *choice
	base, dev *Archive
	mode      string
	modeCur   int

	fb       Fastboot
	tablet   *Tablet
	devCount int

	spin    spinner.Model
	bar     progress.Model
	phases  []string
	plabel  string
	pdone   int64
	ptotal  int64
	log     []string
	started time.Time
	took    time.Duration
	quitAsk bool
}

func newTUI(c *common) tuiModel {
	in := textinput.New()
	in.Prompt = "› "
	in.CharLimit = 200
	sp := spinner.New()
	sp.Spinner = spinner.MiniDot
	sp.Style = lipgloss.NewStyle().Foreground(cRed)
	bar := progress.New(progress.WithSolidFill(string(cRed)), progress.WithoutPercentage())
	return tuiModel{c: c, input: in, spin: sp, bar: bar, loading: true, mode: "update"}
}

func (m tuiModel) Init() tea.Cmd { return tea.Batch(m.spin.Tick, loadChoices) }

// loadChoices lists the images here and, when signed in, the ones on Citadel.
func loadChoices() tea.Msg {
	s := loadSession()
	found := scanImages(searchDirs(s))
	local := map[string]foundImage{}
	for _, f := range found {
		if f.m.Kind != "license" {
			continue
		}
		if cur, ok := local[f.m.License]; !ok || f.m.Build > cur.m.Build {
			local[f.m.License] = f
		}
	}
	var out []choice
	note := ""
	seen := map[string]bool{}
	if s != nil {
		remote, err := s.images()
		if err != nil {
			note = err.Error()
		}
		for _, r := range remote {
			seen[r.License] = true
			title := r.License
			if r.Label != "" {
				title += "  " + r.Label
			}
			if f, ok := local[r.License]; ok && f.m.Build == r.Image.ID {
				if b := baseFor(found, f.m.Release, f.fingerprint); b != nil {
					out = append(out, choice{kind: chLocal, license: r.License, title: title, device: f.path, base: b.path,
						detail: fmt.Sprintf("image %d · %s · on this computer", r.Image.ID, r.Image.Release)})
					continue
				}
			}
			size := r.Image.Bytes
			if r.Base != nil && !haveFile(found, r.Base.File) {
				size += r.Base.Bytes
			}
			d := fmt.Sprintf("image %d · %s · download %s", r.Image.ID, r.Image.Release, human(size))
			if r.Revoked {
				d += " · revoked"
			}
			out = append(out, choice{kind: chRemote, license: r.License, title: title, detail: d})
		}
	}
	for lic, f := range local {
		if seen[lic] {
			continue
		}
		c := choice{kind: chLocal, license: lic, title: lic, device: f.path,
			detail: fmt.Sprintf("image %d · %s · %s", f.m.Build, f.m.Release, shortPath(f.path))}
		if b := baseFor(found, f.m.Release, f.fingerprint); b != nil {
			c.base = b.path
		} else {
			c.detail += " · base archive missing"
		}
		out = append(out, c)
	}
	sort.SliceStable(out, func(i, j int) bool { return out[i].license < out[j].license })
	if s == nil {
		out = append(out, choice{kind: chLogin, title: "Sign in to Citadel", detail: "download the images with a code typed at /connect"})
	} else {
		out = append(out, choice{kind: chLogout, title: "Sign out", detail: fmt.Sprintf("%s · %s", s.Instance, s.User)})
	}
	return choicesMsg{sess: s, choices: out, note: note}
}

// haveFile: an archive with this name (from Citadel's list) is already here.
func haveFile(found []foundImage, name string) bool {
	want := filepath.Base(filepath.FromSlash(name))
	for _, f := range found {
		if filepath.Base(f.path) == want {
			return true
		}
	}
	return false
}

func shortPath(p string) string {
	if len(p) > 48 {
		return "…" + p[len(p)-47:]
	}
	return p
}

// tuiReporter turns work events into messages, at most a few progress updates a second.
type tuiReporter struct {
	p    *tea.Program
	mu   sync.Mutex
	last time.Time
}

func (r *tuiReporter) Phase(label string) { r.p.Send(phaseMsg(label)) }
func (r *tuiReporter) Output(line string) { r.p.Send(outputMsg(line)) }
func (r *tuiReporter) Progress(label string, done, total int64) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if time.Since(r.last) < 80*time.Millisecond && done != total {
		return
	}
	r.last = time.Now()
	r.p.Send(progMsg{label, done, total})
}

var tuiProgram *tea.Program

func (m tuiModel) rep() Reporter { return &tuiReporter{p: tuiProgram} }

func (m tuiModel) openPicked() tea.Cmd {
	ch := *m.picked
	allowLocal := m.c.allowLocal
	return func() tea.Msg {
		base, err := OpenArchive(ch.base)
		if err != nil {
			return readyMsg{err: err}
		}
		dev, err := OpenArchive(ch.device)
		if err != nil {
			base.Close()
			return readyMsg{err: err}
		}
		if err := Pair(base, dev); err != nil {
			base.Close()
			dev.Close()
			return readyMsg{err: err}
		}
		if w := UnreachableCitadel(dev.Manifest); w != "" && !allowLocal {
			base.Close()
			dev.Close()
			return readyMsg{err: errors.New(w + " (start with --allow-local-url to flash it anyway)")}
		}
		return readyMsg{base: base, dev: dev}
	}
}

func (m tuiModel) download() tea.Cmd {
	s, lic, rep := m.sess, m.picked.license, m.rep()
	return func() tea.Msg {
		base, dev, err := s.fetch(lic, "", rep)
		if err != nil {
			return readyMsg{err: err}
		}
		return pathsMsg{base, dev}
	}
}

type pathsMsg struct{ base, dev string }

func (m tuiModel) pollDevices() tea.Cmd {
	fb, base, serial := m.fb, m.base, m.c.serial
	return tea.Tick(time.Second, func(time.Time) tea.Msg {
		serials, err := fb.Devices()
		if err != nil {
			return devicesMsg{err: err}
		}
		if serial == "" && len(serials) != 1 {
			return devicesMsg{n: len(serials)}
		}
		f := fb
		tab, err := Preflight(&f, serial, base, nil)
		if err != nil {
			return devicesMsg{n: len(serials), err: err}
		}
		return devicesMsg{tab: &tab, n: len(serials)}
	})
}

func (m tuiModel) write() tea.Cmd {
	fb, base, dev, mode, work, rep := m.fb, m.base, m.dev, m.mode, m.c.workdir, m.rep()
	fb.Serial = m.tablet.Serial
	return func() tea.Msg { return workDoneMsg{Write(context.Background(), fb, base, dev, mode, work, nil, rep)} }
}

func (m tuiModel) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.w, m.h = msg.Width, msg.Height
		m.bar.Width = min(60, max(20, msg.Width-12))
		return m, nil
	case spinner.TickMsg:
		var cmd tea.Cmd
		m.spin, cmd = m.spin.Update(msg)
		return m, cmd
	case choicesMsg:
		m.loading, m.sess, m.choices, m.note, m.cursor = false, msg.sess, msg.choices, msg.note, 0
		return m, nil
	case linkMsg:
		if msg.err != nil {
			m.sc, m.err = scAddress, msg.err
			return m, textinput.Blink
		}
		m.link, m.sc = msg.l, scCode
		base := m.input.Value()
		l := msg.l
		return m, func() tea.Msg {
			b, _ := citadelBase(base)
			s, err := l.wait(b)
			if err == nil {
				err = saveSession(s)
			}
			return signedMsg{s, err}
		}
	case signedMsg:
		if msg.err != nil {
			m.sc, m.err = scAddress, msg.err
			return m, textinput.Blink
		}
		m.sc, m.loading, m.err = scChoose, true, nil
		return m, loadChoices
	case pathsMsg:
		m.picked.device, m.picked.base = msg.dev, msg.base
		return m, m.openPicked()
	case readyMsg:
		if msg.err != nil {
			m.sc, m.err = scChoose, msg.err
			return m, nil
		}
		m.base, m.dev, m.sc, m.err = msg.base, msg.dev, scMode, nil
		return m, nil
	case devicesMsg:
		if m.sc != scTablet {
			return m, nil
		}
		m.devCount, m.err, m.tablet = msg.n, msg.err, msg.tab
		if msg.tab != nil {
			return m, nil
		}
		return m, m.pollDevices()
	case phaseMsg:
		m.phases = append(m.phases, string(msg))
		m.plabel, m.pdone, m.ptotal = "", 0, 0
		return m, nil
	case outputMsg:
		m.log = append(m.log, string(msg))
		if len(m.log) > 200 {
			m.log = m.log[len(m.log)-200:]
		}
		return m, nil
	case progMsg:
		m.plabel, m.pdone, m.ptotal = msg.label, msg.done, msg.total
		return m, nil
	case workDoneMsg:
		m.sc, m.err, m.took = scDone, msg.err, time.Since(m.started).Round(time.Second)
		return m, nil
	case tea.KeyMsg:
		return m.key(msg)
	}
	if m.sc == scAddress || m.sc == scConfirm {
		var cmd tea.Cmd
		m.input, cmd = m.input.Update(msg)
		return m, cmd
	}
	return m, nil
}

func (m tuiModel) key(k tea.KeyMsg) (tea.Model, tea.Cmd) {
	key := k.String()
	if key == "ctrl+c" {
		if m.sc == scWork && !m.quitAsk {
			m.quitAsk = true
			return m, nil
		}
		return m, tea.Quit
	}
	switch m.sc {
	case scChoose:
		if m.loading {
			return m, nil
		}
		switch key {
		case "q", "esc":
			return m, tea.Quit
		case "up", "k":
			m.cursor = max(0, m.cursor-1)
		case "down", "j":
			m.cursor = min(len(m.choices)-1, m.cursor+1)
		case "home", "g":
			m.cursor = 0
		case "end", "G":
			m.cursor = len(m.choices) - 1
		case "r":
			m.loading, m.err = true, nil
			return m, loadChoices
		case "enter":
			if len(m.choices) == 0 {
				return m, nil
			}
			ch := m.choices[m.cursor]
			m.err = nil
			switch ch.kind {
			case chLogin:
				m.sc = scAddress
				m.input.SetValue("")
				m.input.Placeholder = "citadel.example.org"
				m.input.Focus()
				return m, textinput.Blink
			case chLogout:
				_ = cmdLogoutQuiet()
				m.loading = true
				return m, loadChoices
			case chRemote:
				m.picked, m.sc = &ch, scDownload
				m.phases, m.plabel = nil, ""
				return m, m.download()
			case chLocal:
				if ch.base == "" {
					m.err = errors.New("the base archive for this image is not here: download it from Citadel's Images page, or sign in")
					return m, nil
				}
				m.picked = &ch
				return m, m.openPicked()
			}
		}
	case scAddress:
		switch key {
		case "esc":
			m.sc, m.err = scChoose, nil
			return m, nil
		case "enter":
			base, err := citadelBase(m.input.Value())
			if err != nil {
				m.err = err
				return m, nil
			}
			m.err = nil
			return m, func() tea.Msg {
				l, err := startLink(base)
				return linkMsg{l, err}
			}
		}
		var cmd tea.Cmd
		m.input, cmd = m.input.Update(k)
		return m, cmd
	case scCode:
		if key == "esc" {
			m.sc = scChoose
		}
	case scMode:
		switch key {
		case "esc":
			m.closeArchives()
			m.sc = scChoose
		case "up", "k", "down", "j", "tab":
			m.modeCur = 1 - m.modeCur
		case "enter":
			m.mode = []string{"update", "new"}[m.modeCur]
			bin, err := findTool("fastboot", m.c.fastboot)
			if err != nil {
				m.err = err
				return m, nil
			}
			m.fb = Fastboot{Bin: bin}
			m.sc, m.tablet, m.err = scTablet, nil, nil
			return m, m.pollDevices()
		}
	case scTablet:
		switch key {
		case "esc":
			m.sc = scMode
		case "enter":
			if m.tablet != nil {
				m.sc = scConfirm
				m.input.SetValue("")
				m.input.Placeholder = ""
				if m.mode == "new" {
					m.input.Focus()
					return m, textinput.Blink
				}
			}
		case "r":
			if m.tablet == nil {
				return m, m.pollDevices()
			}
		}
	case scConfirm:
		switch key {
		case "esc":
			m.sc, m.tablet = scTablet, nil
			return m, m.pollDevices()
		case "enter":
			if m.mode == "new" && strings.TrimSpace(m.input.Value()) != "ERASE" {
				m.err = errors.New("type ERASE in capital letters to erase the tablet")
				return m, nil
			}
			m.sc, m.err, m.started, m.phases, m.log = scWork, nil, time.Now(), nil, nil
			return m, m.write()
		}
		if m.mode == "new" {
			var cmd tea.Cmd
			m.input, cmd = m.input.Update(k)
			return m, cmd
		}
	case scDone:
		switch key {
		case "enter", "q", "esc":
			if m.err == nil {
				return m, tea.Quit
			}
			m.sc, m.tablet, m.err = scTablet, nil, nil // try again: the same image and mode
			return m, m.pollDevices()
		}
	}
	return m, nil
}

func (m *tuiModel) closeArchives() {
	if m.base != nil {
		m.base.Close()
	}
	if m.dev != nil {
		m.dev.Close()
	}
	m.base, m.dev = nil, nil
}

func cmdLogoutQuiet() error { return logoutSession(loadSession()) }

// --- drawing ------------------------------------------------------------------------------

var steps = []string{"Image", "Mode", "Tablet", "Write"}

func (m tuiModel) stepIndex() int {
	switch m.sc {
	case scChoose, scAddress, scCode, scDownload:
		return 0
	case scMode:
		return 1
	case scTablet, scConfirm:
		return 2
	case scDone:
		if m.err == nil {
			return len(steps)
		}
		return 3
	default:
		return 3
	}
}

func (m tuiModel) header() string {
	brand := sBrand.Render("LVS") + " " + sTitle.Render("Installer") + sFaint.Render("  "+version)
	var parts []string
	for i, s := range steps {
		switch {
		case i < m.stepIndex():
			parts = append(parts, sOk.Render("✓ "+s))
		case i == m.stepIndex():
			parts = append(parts, sSel.Render("● "+s))
		default:
			parts = append(parts, sFaint.Render("○ "+s))
		}
	}
	return brand + "\n" + strings.Join(parts, sFaint.Render("  ─  ")) + "\n"
}

func (m tuiModel) errLine() string {
	if m.err == nil {
		return ""
	}
	return "\n" + sErr.Render("✗ ") + lipgloss.NewStyle().Foreground(cRed2).Width(max(40, m.w-6)).Render(m.err.Error()) + "\n"
}

func help(keys ...string) string {
	return "\n" + sFaint.Render(strings.Join(keys, "  ·  "))
}

func (m tuiModel) View() string {
	var b strings.Builder
	b.WriteString(m.header() + "\n")
	switch m.sc {
	case scChoose:
		b.WriteString(sTitle.Render("Which tablet image?") + "\n")
		if m.sess != nil {
			b.WriteString(sMuted.Render(fmt.Sprintf("Signed in to %s (%s) as %s", m.sess.Instance, m.sess.URL, m.sess.User)) + "\n")
		} else {
			b.WriteString(sMuted.Render("Images in this folder, next to the program and in the download cache") + "\n")
		}
		b.WriteString("\n")
		if m.loading {
			b.WriteString(m.spin.View() + sMuted.Render(" Looking for images…") + "\n")
			break
		}
		if m.note != "" {
			b.WriteString(sWarn.Render("! "+m.note) + "\n\n")
		}
		if len(m.choices) == 1 && m.choices[0].kind == chLogin {
			b.WriteString(sMuted.Render("No .lvsimg images here.") + "\n\n")
		}
		for i, c := range m.choices {
			cur, title := "  ", c.title
			if c.kind == chLogin || c.kind == chLogout {
				title = "→ " + title
			}
			if i == m.cursor {
				cur = sBrand.Render("▌ ")
				title = sSel.Render(title)
			} else {
				title = lipgloss.NewStyle().Foreground(cText).Render(title)
			}
			b.WriteString(cur + title + "\n" + "  " + sMuted.Render(c.detail) + "\n\n")
		}
		b.WriteString(m.errLine())
		b.WriteString(help("↑↓ choose", "enter continue", "r refresh", "q quit"))
	case scAddress:
		b.WriteString(sTitle.Render("Sign in to Citadel") + "\n")
		b.WriteString(sMuted.Render("The address of your Citadel. A code will appear: type it at <address>/connect.") + "\n\n")
		b.WriteString(m.input.View() + "\n")
		b.WriteString(m.errLine())
		b.WriteString(help("enter continue", "esc back"))
	case scCode:
		b.WriteString(sTitle.Render("Enter this code on Citadel") + "\n\n")
		b.WriteString(lipgloss.NewStyle().MarginLeft(2).Render(sCode.Render(spaced(m.link.UserCode))) + "\n\n")
		b.WriteString(sMuted.Render("Open ") + hyperlink(m.link.URIComplete, sTitle.Render(m.link.URI)) +
			sMuted.Render(" on a phone or computer,") + "\n")
		b.WriteString(sMuted.Render("sign in if asked, type the code and allow the installer.") + "\n\n")
		b.WriteString(m.spin.View() + sMuted.Render(fmt.Sprintf(" Waiting (the code is valid for %d minutes)", m.link.ExpiresIn/60)) + "\n")
		b.WriteString(help("esc cancel"))
	case scDownload:
		b.WriteString(sTitle.Render("Downloading license "+m.picked.license) + "\n")
		b.WriteString(sMuted.Render("Kept in the cache for next time; an interrupted download resumes.") + "\n\n")
		b.WriteString(m.progressView())
	case scMode:
		d := m.dev.Manifest
		b.WriteString(sCard.Render(fmt.Sprintf("%s  %s\n%s", sTitle.Render("License "+d.License),
			sMuted.Render(fmt.Sprintf("image %d · release %s · Sentinel %s", d.Build, d.Release, d.Sentinel)),
			sMuted.Render("Citadel "+orDash(d.CitadelURL)))) + "\n\n")
		b.WriteString(sTitle.Render("What should happen to the tablet's data?") + "\n\n")
		opts := [][2]string{
			{"Update", "keeps the apps, settings and files on the tablet"},
			{"New install", "ERASES everything on the tablet: for a new or reset tablet"},
		}
		for i, o := range opts {
			cur, t := "  ", o[0]
			if i == m.modeCur {
				cur, t = sBrand.Render("▌ "), sSel.Render(t)
			}
			b.WriteString(cur + t + "\n  " + sMuted.Render(o[1]) + "\n\n")
		}
		b.WriteString(m.errLine())
		b.WriteString(help("↑↓ choose", "enter continue", "esc back"))
	case scTablet:
		b.WriteString(sTitle.Render("Connect the tablet in fastboot mode") + "\n\n")
		if m.tablet != nil {
			b.WriteString(sOk.Render("✓ ") + sTitle.Render("Tablet "+m.tablet.Serial) + sMuted.Render("  "+m.tablet.Product+" · bootloader unlocked") + "\n")
			b.WriteString(help("enter continue", "esc back"))
			break
		}
		b.WriteString(sMuted.Render("1. Turn the tablet off.") + "\n")
		b.WriteString(sMuted.Render("2. Hold Volume down + Power; let go of Power at the Lenovo logo,") + "\n")
		b.WriteString(sMuted.Render("   keep Volume down until the fastboot screen appears.") + "\n")
		b.WriteString(sMuted.Render("3. Connect the USB cable to this computer.") + "\n\n")
		switch {
		case m.err != nil:
			b.WriteString(m.errLine())
		case m.devCount > 1:
			b.WriteString(sWarn.Render(fmt.Sprintf("! %d tablets in fastboot mode: leave only one connected (or start with --serial).", m.devCount)) + "\n")
		default:
			b.WriteString(m.spin.View() + sMuted.Render(" Waiting for the tablet…") + "\n")
		}
		b.WriteString(help("esc back"))
	case scConfirm:
		d := m.dev.Manifest
		summary := fmt.Sprintf("%s\n%s\n%s", sTitle.Render("License "+d.License+" → tablet "+m.tablet.Serial),
			sMuted.Render(fmt.Sprintf("image %d · release %s", d.Build, d.Release)),
			sMuted.Render("partitions: "+partitionNames(m.base)))
		if m.mode == "new" {
			b.WriteString(sDanger.Render(summary+"\n\n"+sErr.Render("NEW INSTALL: every app, setting and file on the tablet will be erased.")) + "\n\n")
			b.WriteString(sMuted.Render("Type ERASE to continue:") + "\n" + m.input.View() + "\n")
		} else {
			b.WriteString(sCard.Render(summary+"\n\n"+sOk.Render("Update: the tablet's data and apps are kept.")) + "\n\n")
			b.WriteString(sMuted.Render("Press enter to write the tablet. It takes a few minutes; keep the cable connected.") + "\n")
		}
		b.WriteString(m.errLine())
		b.WriteString(help("enter write", "esc back"))
	case scWork:
		b.WriteString(sTitle.Render("Writing tablet "+m.tablet.Serial) + sMuted.Render("  ·  "+time.Since(m.started).Round(time.Second).String()) + "\n")
		b.WriteString(sWarn.Render("Keep the cable connected until the tablet restarts.") + "\n\n")
		b.WriteString(m.progressView())
		if m.quitAsk {
			b.WriteString("\n" + sErr.Render("Quitting now leaves the tablet half-written. Press ctrl+c again to quit anyway."))
		}
	case scDone:
		if m.err != nil {
			b.WriteString(sErr.Render("✗ Writing did not finish") + "\n\n")
			b.WriteString(lipgloss.NewStyle().Foreground(cRed2).Width(max(40, m.w-4)).Render(m.err.Error()) + "\n\n")
			b.WriteString(m.logView(8))
			b.WriteString(help("enter try again", "ctrl+c quit"))
			break
		}
		b.WriteString(sOk.Render("✓ Done") + sMuted.Render(" in "+m.took.String()+". The tablet is restarting.") + "\n\n")
		if m.mode == "new" {
			b.WriteString(sMuted.Render("At the first start it asks for the license: scan the QR code of license "+m.dev.Manifest.License+".") + "\n")
		}
		b.WriteString(help("enter quit"))
	}
	return lipgloss.NewStyle().Padding(1, 2).Render(b.String())
}

func (m tuiModel) progressView() string {
	var b strings.Builder
	for i, p := range m.phases {
		mark := sOk.Render("✓ ")
		if i == len(m.phases)-1 {
			mark = m.spin.View() + " "
		}
		b.WriteString(mark + p + "\n")
	}
	if m.plabel != "" && m.ptotal > 0 {
		frac := float64(m.pdone) / float64(m.ptotal)
		b.WriteString("\n" + sMuted.Render(m.plabel) + "\n" + m.bar.ViewAs(frac) + sMuted.Render(fmt.Sprintf("  %3.0f%%", frac*100)) + "\n")
	}
	b.WriteString("\n" + m.logView(5))
	return b.String()
}

func (m tuiModel) logView(n int) string {
	lines := m.log
	if len(lines) > n {
		lines = lines[len(lines)-n:]
	}
	var b strings.Builder
	for _, l := range lines {
		b.WriteString(sFaint.Render(trim(l, max(30, m.w-8))) + "\n")
	}
	return b.String()
}

func spaced(code string) string { return strings.Join(strings.Split(code, ""), " ") }

func orDash(s string) string {
	if s == "" {
		return "—"
	}
	return s
}

func partitionNames(a *Archive) string {
	var n []string
	for _, p := range a.Manifest.Partitions {
		n = append(n, p.Name)
	}
	return strings.Join(n, ", ")
}

func runTUI(args []string) error {
	c, err := parse("tui", args)
	if err != nil {
		return err
	}
	m := newTUI(c)
	tuiProgram = tea.NewProgram(m, tea.WithAltScreen())
	final, err := tuiProgram.Run()
	if fm, ok := final.(tuiModel); ok {
		fm.closeArchives()
		if fm.sc == scDone && fm.err == nil {
			fmt.Printf("Tablet written in %s; it is restarting.\n", fm.took)
		}
	}
	return err
}
