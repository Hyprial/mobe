//go:build darwin || linux

package mobileipc

import (
	"context"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"syscall"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/privatefs"
)

func bindParent(pid int) func() bool {
	return func() bool { return pid > 1 && os.Getppid() == pid }
}

func unixAddress(target string) string {
	if legacy, ok := strings.CutPrefix(target, "unix:"); ok {
		return legacy
	}
	return fmt.Sprintf("%s/mobe-mobile-%d-%s/s", mobileRoot, os.Geteuid(), strings.TrimPrefix(target, "local:"))
}

func hasOwnerMode(path string, uid uint32, mode os.FileMode) bool {
	info, err := os.Lstat(path)
	if err != nil || info.Mode() != mode {
		return false
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	return ok && stat.Uid == uid
}

func validRoot() bool {
	info, err := os.Lstat(mobileRoot)
	if err != nil || !info.IsDir() || info.Mode()&(os.ModeSticky|os.ModeSetuid|os.ModeSetgid) != os.ModeSticky {
		return false
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	return ok && stat.Uid == 0
}

func validateEndpoint(target string) error {
	if strings.HasPrefix(target, "unix:") {
		if privatefs.ProxyTarget(target, os.Lstat) != nil {
			return errEndpoint
		}
		return nil
	}
	address := unixAddress(target)
	if !validRoot() || !hasOwnerMode(filepath.Dir(address), uint32(os.Geteuid()), os.ModeDir|0700) || !privateSocket(address) {
		return errEndpoint
	}
	return nil
}

func privateSocket(address string) bool {
	return hasOwnerMode(address, uint32(os.Geteuid()), os.ModeSocket|0600)
}

func dialEndpoint(ctx context.Context, target string) (net.Conn, error) {
	address := unixAddress(target)
	if strings.HasPrefix(target, "unix:") && !privateSocket(address) {
		return nil, errEndpoint
	}
	conn, err := (&net.Dialer{}).DialContext(ctx, "unix", address)
	if err != nil {
		return nil, errEndpoint
	}
	if !isParentSocket(conn.(*net.UnixConn)) {
		_ = conn.Close()
		return nil, errParent
	}
	return conn, nil
}

func isParentSocket(conn *net.UnixConn) bool {
	raw, err := conn.SyscallConn()
	if err != nil {
		return false
	}
	var verified bool
	err = raw.Control(func(fd uintptr) {
		pid, uid, err := unixPeer(int(fd))
		verified = err == nil && pid == parentPID && uid == uint32(os.Geteuid())
	})
	return err == nil && verified
}
