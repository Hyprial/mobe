package mobilefixture

import (
	"net"
	"testing"

	winio "github.com/tailscale/go-winio"
	"golang.org/x/sys/windows"
)

func listen(t testing.TB, nonce string) net.Listener {
	t.Helper()
	user, err := windows.GetCurrentProcessToken().GetTokenUser()
	if err != nil {
		t.Fatal(err)
	}
	listener, err := winio.ListenPipe(`\\.\pipe\mobe-mobile-`+nonce, &winio.PipeConfig{
		SecurityDescriptor: "D:P(A;;GA;;;" + user.User.Sid.String() + ")",
		InputBufferSize:    4096,
		OutputBufferSize:   4096,
	})
	if err != nil {
		t.Fatal(err)
	}
	return listener
}
