package mobileipc

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"os/exec"
	"runtime"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/mobilefixture"
)

func TestMobileLocalTargets(t *testing.T) {
	data, err := os.ReadFile("../../../../contract/sidecar-tailcat/mobile-local-v1.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases struct{ Valid, Invalid []string }
	if err := json.Unmarshal(data, &cases); err != nil || len(cases.Valid) == 0 || len(cases.Invalid) == 0 {
		t.Fatalf("bad target vectors: %v", err)
	}
	for _, target := range cases.Valid {
		if !localTarget.MatchString(target) || !ValidSyntax(target) {
			t.Fatalf("wrong platform admission for %q", target)
		}
	}
	for _, target := range cases.Invalid {
		if localTarget.MatchString(target) || ValidSyntax(target) || Validate(target) == nil {
			t.Fatalf("accepted noncanonical target %q", target)
		}
	}
}

func TestMobileDialOnlyToParent(t *testing.T) {
	if target := os.Getenv("TEST_MOBILEIPC_DIAL_TARGET"); target != "" {
		conn, err := Dial(t.Context(), target)
		if err != nil {
			t.Fatal(err)
		}
		defer conn.Close()
		if _, err := conn.Write([]byte("ok")); err != nil {
			t.Fatal(err)
		}
		return
	}

	target, listener := mobilefixture.Listen(t)
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	targets := []string{target}
	if runtime.GOOS != "windows" {
		targets = append(targets, "unix:"+listener.Addr().String())
	} else if ValidSyntax("unix:/run/mobe/s") {
		t.Fatal("legacy Unix targets must be rejected on Windows")
	}
	for _, dest := range targets {
		accepted := acceptMobileFixture(listener)
		ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
		cmd := exec.CommandContext(ctx, exe, "-test.run=^TestMobileDialOnlyToParent$")
		cmd.Env = append(os.Environ(), "TEST_MOBILEIPC_DIAL_TARGET="+dest)
		out, err := cmd.CombinedOutput()
		if err != nil {
			cancel()
			t.Fatalf("dial from child: %v\n%s", err, out)
		}
		peer := takeMobileFixture(t, ctx, accepted)
		cancel()
		var buf [2]byte
		_, err = io.ReadFull(peer, buf[:])
		_ = peer.Close()
		if err != nil || string(buf[:]) != "ok" {
			t.Fatalf("payload from verified child = %q, %v", buf, err)
		}
	}

	accepted := acceptMobileFixture(listener)
	conn, err := Dial(t.Context(), target)
	if conn != nil {
		_ = conn.Close()
	}
	if !errors.Is(err, errParent) {
		t.Fatalf("dial to non-parent = %v, want parent rejection", err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	peer := takeMobileFixture(t, ctx, accepted)
	defer peer.Close()
	if n, err := peer.Read(make([]byte, 1)); n != 0 || !errors.Is(err, io.EOF) {
		t.Fatalf("non-parent received data or stayed open: n=%d, err=%v", n, err)
	}
}

type fixtureResult struct {
	conn net.Conn
	err  error
}

func acceptMobileFixture(listener net.Listener) <-chan fixtureResult {
	result := make(chan fixtureResult, 1)
	go func() {
		conn, err := listener.Accept()
		result <- fixtureResult{conn, err}
	}()
	return result
}

func takeMobileFixture(t *testing.T, ctx context.Context, accepted <-chan fixtureResult) net.Conn {
	t.Helper()
	select {
	case result := <-accepted:
		if result.err != nil {
			t.Fatal(result.err)
		}
		if err := result.conn.SetReadDeadline(time.Now().Add(5 * time.Second)); err != nil {
			_ = result.conn.Close()
			t.Fatal(err)
		}
		return result.conn
	case <-ctx.Done():
		t.Fatal("mobile fixture did not accept")
		return nil
	}
}

func TestMobileDialCanceled(t *testing.T) {
	target, _ := mobilefixture.Listen(t)
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if conn, err := Dial(ctx, target); conn != nil || !errors.Is(err, context.Canceled) {
		t.Fatalf("canceled dial = %v, %v", conn, err)
	}
}
