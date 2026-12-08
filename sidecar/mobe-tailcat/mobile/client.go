// Mobile Tailcat client lifecycle. Open returns the introduction-pinned target
// key only after the pinned engine's live Ping; Ping alone is not peer identity
// authentication. DialTCPPort authenticates that target by completing the
// WireGuard handshake with its pinned key. Forced DERP selects the dependency's
// explicit forced-relay mode; close and rebind correctness must be demonstrated
// on that pinned path without abandoning goroutines in the background. Path mode
// is process-wide in the locked dependency, so conflicting live modes are
// rejected and the previous environment is restored after close.
package main

import (
	"context"
	"errors"
	"net"
	"os"
	"sync"
	"time"

	"github.com/tailscale/tailcat"
	"tailscale.com/envknob"
	"tailscale.com/types/key"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/mobile/internal/platform"
)

var (
	errKeyMismatch = errors.New("server public key mismatch")
	errModeBusy    = errors.New("conflicting Tailcat path mode is active")
)

type Config struct {
	Address              string
	ClientPrivate        string
	ExpectedServerPublic string
	ForceDERP            bool
	Timeout              time.Duration
}

type Client struct {
	native       *tailcat.Client
	serverPublic string
	forceDERP    bool
	closeOnce    sync.Once
	closeErr     error
}

var pathMode = struct {
	sync.Mutex
	active   int
	forced   bool
	previous string
	wasSet   bool
}{}

func acquirePathMode(force bool) error {
	pathMode.Lock()
	defer pathMode.Unlock()
	if pathMode.active > 0 && pathMode.forced != force {
		return errModeBusy
	}
	if pathMode.active == 0 {
		pathMode.forced = force
		if force {
			pathMode.previous, pathMode.wasSet = os.LookupEnv("TS_DEBUG_ALWAYS_USE_DERP")
			envknob.Setenv("TS_DEBUG_ALWAYS_USE_DERP", "true")
		}
	}
	pathMode.active++
	return nil
}

func releasePathMode(force bool) {
	pathMode.Lock()
	defer pathMode.Unlock()
	if pathMode.active == 0 {
		return
	}
	pathMode.active--
	if pathMode.active > 0 || !force {
		return
	}
	if pathMode.wasSet {
		envknob.Setenv("TS_DEBUG_ALWAYS_USE_DERP", pathMode.previous)
	} else {
		envknob.Setenv("TS_DEBUG_ALWAYS_USE_DERP", "")
		_ = os.Unsetenv("TS_DEBUG_ALWAYS_USE_DERP")
	}
	pathMode.previous = ""
	pathMode.wasSet = false
}

func Open(config Config) (*Client, error) {
	if config.Timeout <= 0 {
		config.Timeout = 30 * time.Second
	}
	info, err := tailcat.ParseAddr(tailcat.Addr(config.Address))
	if err != nil {
		return nil, withCode(CodeInvalidArgument, err)
	}
	if info.ServerPublic.String() != config.ExpectedServerPublic {
		return nil, errKeyMismatch
	}
	var master key.NodePrivate
	if err := master.UnmarshalText([]byte(config.ClientPrivate)); err != nil {
		return nil, withCode(CodeInvalidArgument, err)
	}
	derived, err := keys.DeriveClientPrivate(master, info.ServerPublic.NodePublic)
	if err != nil {
		return nil, withCode(CodeInvalidArgument, err)
	}
	if err := acquirePathMode(config.ForceDERP); err != nil {
		return nil, err
	}
	platform.Install()
	keepMode := false
	defer func() {
		if !keepMode {
			releasePathMode(config.ForceDERP)
		}
	}()
	native := &tailcat.Client{Key: derived, Server: tailcat.Addr(config.Address), Logf: func(string, ...any) {}}
	ctx, cancel := context.WithTimeout(context.Background(), config.Timeout)
	defer cancel()
	if _, err := native.Ping(ctx); err != nil {
		_ = native.Close()
		return nil, err
	}
	keepMode = true
	return &Client{native: native, serverPublic: info.ServerPublic.String(), forceDERP: config.ForceDERP}, nil
}

func (c *Client) ServerPublic() string {
	return c.serverPublic
}

func (c *Client) Ping(ctx context.Context) error {
	_, err := c.native.Ping(ctx)
	return err
}

func (c *Client) Dial(ctx context.Context, port uint16) (net.Conn, error) {
	return c.native.DialTCPPort(ctx, port)
}

func (c *Client) Close() error {
	c.closeOnce.Do(func() {
		c.closeErr = c.native.Close()
		releasePathMode(c.forceDERP)
	})
	return c.closeErr
}

func main() {}
