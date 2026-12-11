package main

// lvs-installer adb-tunnel: adb to a tablet through LVS Citadel (M7).
//
// The Owner opens a tunnel on the license page (tablet in maintenance with wireless
// debugging) and gets a token. This command listens on a local port; every connection adb
// makes to it becomes a WebSocket to Citadel (/api/v1/tunnel), which relays the bytes over
// the tablet's live channel to its adbd. Only the standard library: the WebSocket client is
// the few lines RFC 6455 needs for binary frames.

import (
	"bufio"
	"crypto/rand"
	"encoding/base64"
	"encoding/binary"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"os/signal"
	"strings"
	"sync"
	"time"
)

func cmdTunnel(args []string) error {
	fs := flag.NewFlagSet("adb-tunnel", flag.ContinueOnError)
	citadel := fs.String("citadel", "", "Citadel address, e.g. https://citadel.example.org")
	token := fs.String("token", os.Getenv("LVS_TUNNEL_TOKEN"), "tunnel token from the license page (or LVS_TUNNEL_TOKEN)")
	listen := fs.String("listen", "127.0.0.1:15555", "local address for adb connect")
	withScrcpy := fs.Bool("scrcpy", false, "also connect adb and open the tablet's screen with scrcpy (view only)")
	control := fs.Bool("control", false, "with --scrcpy: mouse and keyboard reach the tablet")
	adbFlag := fs.String("adb", "", "path to adb (for --scrcpy)")
	scrcpyFlag := fs.String("scrcpy-path", "", "path to scrcpy (for --scrcpy)")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if *citadel == "" || *token == "" {
		return errors.New("--citadel and --token are needed")
	}
	u, err := url.Parse(strings.TrimRight(*citadel, "/") + "/api/v1/tunnel")
	if err != nil || (u.Scheme != "https" && u.Scheme != "http") {
		return fmt.Errorf("bad --citadel address: %s", *citadel)
	}
	if u.Scheme == "http" && !isLocal(u.Hostname()) {
		return errors.New("--citadel must be https (http only for a local Citadel)")
	}
	ln, err := net.Listen("tcp", *listen)
	if err != nil {
		return err
	}
	defer ln.Close()
	stop := make(chan os.Signal, 1)
	signal.Notify(stop, os.Interrupt)
	go func() { <-stop; ln.Close() }()
	if !*withScrcpy {
		fmt.Printf("Tunnel ready. In another terminal:\n\n    adb connect %s\n\nCtrl+C closes the tunnel on this PC (on Citadel it stays open until it expires or is closed).\n", *listen)
		serve(ln, u, *token)
		return nil
	}
	adb, err := findTool("adb", *adbFlag)
	if err != nil {
		return err
	}
	scrcpy, err := findTool("scrcpy", *scrcpyFlag)
	if err != nil {
		return errors.New("scrcpy not found: install it (https://github.com/Genymobile/scrcpy) or pass --scrcpy-path")
	}
	go serve(ln, u, *token)
	defer exec.Command(adb, "disconnect", *listen).Run()
	return runScrcpy(adb, scrcpy, *listen, *control)
}

// serve: every connection adb makes to the local port becomes a WebSocket to Citadel.
func serve(ln net.Listener, u *url.URL, token string) {
	for {
		c, err := ln.Accept()
		if err != nil {
			fmt.Println("\ntunnel closed")
			return
		}
		go func() {
			defer c.Close()
			ws, err := dial(u, token)
			if err != nil {
				fmt.Fprintln(os.Stderr, "connection refused:", err)
				return
			}
			defer ws.Close()
			fmt.Println("adb connected")
			relay(c, ws)
			fmt.Println("adb disconnected")
		}()
	}
}

// runScrcpy connects adb through the tunnel and opens scrcpy on it: H.264, no audio, view
// only unless control is asked for (then the mouse and keyboard reach the tablet). Nothing
// shows on the tablet. Returns when the scrcpy window is closed.
func runScrcpy(adb, scrcpy, serial string, control bool) error {
	out, err := exec.Command(adb, "connect", serial).CombinedOutput()
	if err != nil || !strings.Contains(string(out), "connected") {
		return fmt.Errorf("adb connect %s: %s", serial, strings.TrimSpace(string(out)))
	}
	if err := exec.Command(adb, "-s", serial, "wait-for-device").Run(); err != nil {
		return fmt.Errorf("adb: %w", err)
	}
	args := []string{"--serial", serial, "--no-audio", "--video-codec=h264", "--video-bit-rate=4M", "--max-fps=30",
		"--window-title=LVS · " + serial}
	if control {
		fmt.Println("Opening the screen with control: mouse and keyboard reach the tablet.")
	} else {
		args = append(args, "--no-control")
		fmt.Println("Opening the screen, view only (add --control to use mouse and keyboard).")
	}
	cmd := exec.Command(scrcpy, args...)
	cmd.Env = append(os.Environ(), "ADB="+adb) // the same adb that holds the connection
	cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("scrcpy: %w", err)
	}
	return nil
}

func isLocal(host string) bool {
	ip := net.ParseIP(host)
	return host == "localhost" || (ip != nil && ip.IsLoopback())
}

// wsConn: binary WebSocket frames over the upgraded HTTP connection.
type wsConn struct {
	rw  io.ReadWriteCloser
	br  *bufio.Reader
	wmu sync.Mutex
}

func dial(u *url.URL, token string) (*wsConn, error) {
	key := make([]byte, 16)
	rand.Read(key)
	req, _ := http.NewRequest("GET", u.String(), nil)
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("Connection", "Upgrade")
	req.Header.Set("Upgrade", "websocket")
	req.Header.Set("Sec-WebSocket-Version", "13")
	req.Header.Set("Sec-WebSocket-Key", base64.StdEncoding.EncodeToString(key))
	client := &http.Client{Transport: &http.Transport{Proxy: http.ProxyFromEnvironment,
		TLSHandshakeTimeout: 15 * time.Second, ResponseHeaderTimeout: 20 * time.Second}}
	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	if resp.StatusCode != http.StatusSwitchingProtocols {
		resp.Body.Close()
		if resp.StatusCode == http.StatusForbidden {
			return nil, errors.New("Citadel refused the tunnel: token closed or expired, tablet not in maintenance with wireless debugging, tablet offline, or 2 connections already open")
		}
		return nil, fmt.Errorf("Citadel answered %s", resp.Status)
	}
	rw, ok := resp.Body.(io.ReadWriteCloser)
	if !ok {
		resp.Body.Close()
		return nil, errors.New("no WebSocket connection")
	}
	return &wsConn{rw: rw, br: bufio.NewReaderSize(rw, 64*1024)}, nil
}

func (w *wsConn) Close() error {
	w.write(0x8, []byte{0x03, 0xe8}) // 1000, normal
	return w.rw.Close()
}

func (w *wsConn) write(op byte, p []byte) error {
	w.wmu.Lock()
	defer w.wmu.Unlock()
	h := []byte{0x80 | op}
	switch n := len(p); {
	case n < 126:
		h = append(h, 0x80|byte(n))
	case n < 65536:
		h = append(h, 0x80|126, byte(n>>8), byte(n))
	default:
		h = append(h, 0x80|127)
		h = binary.BigEndian.AppendUint64(h, uint64(n))
	}
	mask := make([]byte, 4)
	rand.Read(mask)
	h = append(h, mask...)
	out := make([]byte, len(h)+len(p))
	copy(out, h)
	for i := range p {
		out[len(h)+i] = p[i] ^ mask[i%4]
	}
	_, err := w.rw.Write(out)
	return err
}

// next returns the payload of the next data frame; io.EOF when the peer closes normally.
func (w *wsConn) next() ([]byte, error) {
	for {
		var h [2]byte
		if _, err := io.ReadFull(w.br, h[:]); err != nil {
			return nil, err
		}
		op := h[0] & 0x0f
		n := uint64(h[1] & 0x7f)
		switch n {
		case 126:
			var b [2]byte
			if _, err := io.ReadFull(w.br, b[:]); err != nil {
				return nil, err
			}
			n = uint64(binary.BigEndian.Uint16(b[:]))
		case 127:
			var b [8]byte
			if _, err := io.ReadFull(w.br, b[:]); err != nil {
				return nil, err
			}
			n = binary.BigEndian.Uint64(b[:])
		}
		if n > 16<<20 {
			return nil, errors.New("frame too large")
		}
		var mask []byte
		if h[1]&0x80 != 0 {
			mask = make([]byte, 4)
			if _, err := io.ReadFull(w.br, mask); err != nil {
				return nil, err
			}
		}
		p := make([]byte, n)
		if _, err := io.ReadFull(w.br, p); err != nil {
			return nil, err
		}
		if mask != nil {
			for i := range p {
				p[i] ^= mask[i%4]
			}
		}
		switch op {
		case 0x0, 0x1, 0x2:
			return p, nil
		case 0x8:
			if len(p) >= 2 {
				if code := binary.BigEndian.Uint16(p); code != 1000 {
					return nil, fmt.Errorf("closed by Citadel (%d %s)", code, p[2:])
				}
			}
			return nil, io.EOF
		case 0x9:
			w.write(0xA, p)
		}
	}
}

func relay(c net.Conn, ws *wsConn) {
	done := make(chan struct{}, 2)
	go func() {
		buf := make([]byte, 32*1024)
		for {
			n, err := c.Read(buf)
			if n > 0 && ws.write(0x2, buf[:n]) != nil {
				break
			}
			if err != nil {
				break
			}
		}
		done <- struct{}{}
	}()
	go func() {
		for {
			p, err := ws.next()
			if err != nil {
				if !errors.Is(err, io.EOF) {
					fmt.Fprintln(os.Stderr, err)
				}
				break
			}
			if _, err := c.Write(p); err != nil {
				break
			}
		}
		done <- struct{}{}
	}()
	<-done
}
