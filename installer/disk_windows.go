//go:build windows

package main

import "golang.org/x/sys/windows"

// freeSpace is the space available to this user in the folder (or its nearest existing parent).
func freeSpace(dir string) (int64, error) {
	p, err := windows.UTF16PtrFromString(existingParent(dir))
	if err != nil {
		return 0, err
	}
	var avail, total, free uint64
	if err := windows.GetDiskFreeSpaceEx(p, &avail, &total, &free); err != nil {
		return 0, err
	}
	return int64(avail), nil
}
