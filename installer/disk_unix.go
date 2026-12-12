//go:build !windows

package main

import "golang.org/x/sys/unix"

// freeSpace is the space available to this user in the folder (or its nearest existing parent).
func freeSpace(dir string) (int64, error) {
	var st unix.Statfs_t
	if err := unix.Statfs(existingParent(dir), &st); err != nil {
		return 0, err
	}
	return int64(st.Bavail) * int64(st.Bsize), nil
}
