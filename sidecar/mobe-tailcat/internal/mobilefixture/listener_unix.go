//go:build darwin || linux

package mobilefixture

import (
	"fmt"
	"net"
	"os"
	"path/filepath"
	"runtime"
	"testing"
)

func listen(t testing.TB, nonce string) net.Listener {
	t.Helper()
	root := "/tmp"
	if runtime.GOOS == "darwin" {
		root = "/private/tmp"
	}
	dir := filepath.Join(root, fmt.Sprintf("mobe-mobile-%d-%s", os.Geteuid(), nonce))
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Remove(dir) })
	address := filepath.Join(dir, "s")
	listener, err := net.Listen("unix", address)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(address, 0600); err != nil {
		_ = listener.Close()
		t.Fatal(err)
	}
	return listener
}
