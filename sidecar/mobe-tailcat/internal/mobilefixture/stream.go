// Loopback helpers for checking the peer identity and lifecycle of a mobile stream.
package mobilefixture

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"testing"
	"time"

	"github.com/tailscale/tailcat"
)

func ServeStream(listener net.Listener, proxyV2Signature [12]byte) error {
	conn, err := listener.Accept()
	if err != nil {
		return err
	}
	defer conn.Close()
	if err := conn.SetDeadline(time.Now().Add(15 * time.Second)); err != nil {
		return err
	}
	var pre [16]byte
	if _, err := io.ReadFull(conn, pre[:]); err != nil {
		return err
	}
	pay := make([]byte, int(binary.BigEndian.Uint16(pre[14:16])))
	if _, err := io.ReadFull(conn, pay); err != nil {
		return err
	}
	if string(pre[:12]) != string(proxyV2Signature[:]) || pre[12] != 0x21 || pre[13] != 0x21 || len(pay) < 39 || pay[36] != 0xe0 || int(binary.BigEndian.Uint16(pay[37:39])) != len(pay)-39 {
		return errors.New("bad PROXY v2 header")
	}
	buf := make([]byte, len("ping-mobile"))
	if _, err := io.ReadFull(conn, buf); err != nil || string(buf) != "ping-mobile" {
		return fmt.Errorf("parent payload = %q, %v", buf, err)
	}
	if _, err := conn.Write(append([]byte("pong-mobile"), pay[39:]...)); err != nil {
		return err
	}
	if n, err := conn.Read(buf[:1]); n != 0 || !errors.Is(err, io.EOF) {
		return fmt.Errorf("parent expected stream close: n=%d, err=%v", n, err)
	}
	return nil
}

func OpenStream(t *testing.T, client *tailcat.Client, peer string) net.Conn {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
	defer cancel()
	stream, err := client.DialTCPPort(ctx, 7449)
	if err != nil {
		t.Fatalf("mobile dial: %v", err)
	}
	t.Cleanup(func() { _ = stream.Close() })
	_ = stream.SetDeadline(time.Now().Add(10 * time.Second))
	if _, err := stream.Write([]byte("ping-mobile")); err != nil {
		t.Fatal(err)
	}
	reply := make([]byte, len("pong-mobile")+len(peer))
	if _, err := io.ReadFull(stream, reply); err != nil || string(reply) != "pong-mobile"+peer {
		t.Fatalf("reply and TLV 0xE0 = %q, %v", reply, err)
	}
	return stream
}

func RequireClosed(t *testing.T, stream net.Conn) {
	t.Helper()
	_ = stream.SetReadDeadline(time.Now().Add(3 * time.Second))
	n, err := stream.Read(make([]byte, 1))
	var netErr net.Error
	if n != 0 || err == nil || (errors.As(err, &netErr) && netErr.Timeout()) {
		t.Fatalf("stream did not close promptly: n=%d err=%v", n, err)
	}
}
