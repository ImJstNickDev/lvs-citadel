package main

// Windows builds are GUI-subsystem programs (-H windowsgui) so a double click opens no console
// window. Started from cmd or PowerShell, they attach to that console so the CLI still prints.

import (
	"os"

	"golang.org/x/sys/windows"
)

func init() {
	attach := windows.NewLazySystemDLL("kernel32.dll").NewProc("AttachConsole")
	const attachParentProcess = ^uintptr(0) // (DWORD)-1
	if r, _, _ := attach.Call(attachParentProcess); r == 0 {
		return // no parent console: double click
	}
	if h, err := windows.CreateFile(windows.StringToUTF16Ptr("CONOUT$"), windows.GENERIC_READ|windows.GENERIC_WRITE,
		windows.FILE_SHARE_WRITE, nil, windows.OPEN_EXISTING, 0, 0); err == nil {
		os.Stdout = os.NewFile(uintptr(h), "/dev/stdout")
		os.Stderr = os.NewFile(uintptr(h), "/dev/stderr")
	}
	if h, err := windows.CreateFile(windows.StringToUTF16Ptr("CONIN$"), windows.GENERIC_READ|windows.GENERIC_WRITE,
		windows.FILE_SHARE_READ, nil, windows.OPEN_EXISTING, 0, 0); err == nil {
		os.Stdin = os.NewFile(uintptr(h), "/dev/stdin")
	}
}
