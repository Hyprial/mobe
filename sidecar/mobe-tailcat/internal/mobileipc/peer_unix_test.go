//go:build darwin || linux

package mobileipc

import (
	"errors"
	"net"
	"os"
	"path/filepath"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/mobilefixture"
)

func TestMobileDialRejectsUnsafeUnixEndpoint(t *testing.T) {
	for _, test := range []struct {
		name, element string
		mode          os.FileMode
	}{
		{"wide directory", "dir", 0755},
		{"wide socket", "socket", 0666},
		{"linked directory", "dir", 0},
		{"linked socket", "socket", 0},
	} {
		t.Run(test.name, func(t *testing.T) {
			target, listener := mobilefixture.Listen(t)
			socket := listener.Addr().String()
			element := socket
			if test.element == "dir" {
				element = filepath.Dir(socket)
			}
			if test.mode != 0 {
				if err := os.Chmod(element, test.mode); err != nil {
					t.Fatal(err)
				}
			} else {
				dest := element + "-real"
				if err := os.Rename(element, dest); err != nil {
					t.Fatal(err)
				}
				t.Cleanup(func() {
					_ = os.Remove(element)
					if err := os.Rename(dest, element); err != nil {
						t.Error(err)
					}
				})
				if err := os.Symlink(dest, element); err != nil {
					t.Fatal(err)
				}
			}
			for _, target := range []string{target, "unix:" + socket} {
				conn, err := Dial(t.Context(), target)
				if conn != nil {
					_ = conn.Close()
				}
				if !errors.Is(err, errEndpoint) {
					t.Fatalf("unsafe endpoint not rejected: %v", err)
				}
			}
		})
	}
}

func TestMobileRejectsUnavailablePeerCredentials(t *testing.T) {
	_, listener := mobilefixture.Listen(t)
	conn, err := net.DialUnix("unix", nil, listener.Addr().(*net.UnixAddr))
	if err != nil {
		t.Fatal(err)
	}
	if err := conn.Close(); err != nil {
		t.Fatal(err)
	}
	if isParentSocket(conn) {
		t.Fatal("closed handle was accepted as parent")
	}
}
