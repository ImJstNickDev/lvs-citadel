//go:build !gui

package main

import "errors"

// Built without the GUI (CGO_ENABLED=0 builds): no arguments start the TUI.
func guiUsable() bool { return false }

func runGUI(*common) error {
	return errors.New("this lvs-installer was built without the graphical interface")
}
