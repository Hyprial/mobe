// These tests start a real engine against a relay list server that is refused,
// silent, broken or healthy. The daemon stops waiting for a start after ten
// seconds, so every failure must be answered before that.

package offlinestarttest

import (
	"context"
	"crypto/sha256"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"testing"
	"time"

	"github.com/tailscale/tailcat"
	"tailscale.com/tailcfg"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/engine"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/homeregion"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/labrelay"
)

const daemonWait = 9500 * time.Millisecond

func relayList(t *testing.T) http.HandlerFunc {
	t.Helper()
	config := labrelay.Start(t).Config()
	conn, err := tls.Dial("tcp", net.JoinHostPort(config.Host, strconv.Itoa(config.DERPPort)), &tls.Config{InsecureSkipVerify: true})
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	node := &tailcfg.DERPNode{
		Name: "lab", RegionID: 1, HostName: config.Host, IPv4: config.Host, IPv6: "none", STUNTestIP: config.Host,
		DERPPort: config.DERPPort, STUNPort: config.STUNPort,
		CertName: fmt.Sprintf("sha256-raw:%x", sha256.Sum256(conn.ConnectionState().PeerCertificates[0].Raw)),
	}
	list := &tailcfg.DERPMap{Regions: map[tailcfg.DERPRegionID]*tailcfg.DERPRegion{
		1: {RegionID: 1, RegionCode: "lab", Nodes: []*tailcfg.DERPNode{node}},
	}}
	return func(w http.ResponseWriter, _ *http.Request) { _ = json.NewEncoder(w).Encode(list) }
}

func config(t *testing.T, listURL string) engine.UpConfig {
	t.Helper()
	dir := t.TempDir()
	keyFile := filepath.Join(dir, "key")
	if _, err := keys.Generate(keyFile, false); err != nil {
		t.Fatal(err)
	}
	return engine.UpConfig{
		KeyFile: keyFile, PeerPort: 7447, AddressFile: filepath.Join(dir, "address"),
		DERPMapURL: listURL, DERPMapCacheDir: filepath.Join(dir, "cache"),
	}
}

func start(t *testing.T, eng *engine.Engine, cfg engine.UpConfig) error {
	t.Helper()
	began := time.Now()
	_, _, err := eng.Up(t.Context(), cfg)
	if took := time.Since(began); took > daemonWait {
		t.Fatalf("start answered after %s, the daemon had stopped waiting", took)
	}
	return err
}

func wantWaiting(t *testing.T, err error) {
	t.Helper()
	if !errors.Is(err, engine.ErrRelayMapUnreachable) {
		t.Fatalf("start failed with %v, want ErrRelayMapUnreachable", err)
	}
}

func silent(t *testing.T) *httptest.Server {
	t.Helper()
	release := make(chan struct{})
	server := httptest.NewServer(http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) {
		select {
		case <-release:
		case <-r.Context().Done():
		}
	}))
	t.Cleanup(func() { close(release); server.Close() })
	return server
}

func TestRefusedListThenRecovery(t *testing.T) {
	handler := relayList(t)
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	address := listener.Addr().String()
	listener.Close()
	cfg, eng := config(t, "http://"+address), &engine.Engine{}
	wantWaiting(t, start(t, eng, cfg))
	if _, err := os.Stat(cfg.AddressFile); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("a failed start touched the address file: %v", err)
	}

	back, err := net.Listen("tcp", address)
	if err != nil {
		t.Fatal(err)
	}
	server := &http.Server{Handler: handler}
	go func() { _ = server.Serve(back) }()
	defer server.Close()
	if err := start(t, eng, cfg); err != nil {
		t.Fatalf("start after the network came back: %v", err)
	}
	eng.Down()
}

func TestSilentListServerIsAnsweredInTime(t *testing.T) {
	wantWaiting(t, start(t, &engine.Engine{}, config(t, silent(t).URL)))
}

func TestSilentDefaultListIsAnsweredInTimeWithoutAPreviousRegion(t *testing.T) {
	fetch := homeregion.Default.Fetch
	defer func() { homeregion.Default.Fetch = fetch }()
	homeregion.Default.Fetch = func(ctx context.Context) (*tailcfg.DERPMap, error) {
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-time.After(daemonWait + time.Second):
			return nil, errors.New("the fetch had no deadline")
		}
	}
	err := start(t, &engine.Engine{}, config(t, ""))
	wantWaiting(t, err)
	address, parseErr := url.Parse(tailcat.DefaultDERPMapURL)
	if parseErr != nil {
		t.Fatal(parseErr)
	}
	if got := engine.RelayMapHost(err); got == "" || got != address.Hostname() {
		t.Fatalf("host %q, want %q", got, address.Hostname())
	}
}

func TestOnlyTemporaryServerAnswersWait(t *testing.T) {
	answer := func(status int, body string) http.HandlerFunc {
		return func(w http.ResponseWriter, _ *http.Request) {
			w.WriteHeader(status)
			_, _ = w.Write([]byte(body))
		}
	}
	for name, tt := range map[string]struct {
		handler http.HandlerFunc
		waiting bool
	}{
		"busy server":        {answer(http.StatusServiceUnavailable, ""), true},
		"too many requests":  {answer(http.StatusTooManyRequests, ""), true},
		"wrong address":      {answer(http.StatusNotFound, ""), false},
		"unreadable content": {answer(http.StatusOK, "<html>"), false},
		"empty list":         {answer(http.StatusOK, "{}"), false},
	} {
		t.Run(name, func(t *testing.T) {
			server := httptest.NewServer(tt.handler)
			defer server.Close()
			err := start(t, &engine.Engine{}, config(t, server.URL))
			if err == nil {
				t.Fatal("start succeeded")
			}
			if got := errors.Is(err, engine.ErrRelayMapUnreachable); got != tt.waiting {
				t.Fatalf("waiting = %v, want %v: %v", got, tt.waiting, err)
			}
		})
	}
}

func TestUntrustedListServerHasItsOwnAnswer(t *testing.T) {
	secure := httptest.NewTLSServer(relayList(t))
	defer secure.Close()
	plain := httptest.NewServer(relayList(t))
	defer plain.Close()
	for name, address := range map[string]string{
		"unknown issuer": secure.URL,
		"not TLS":        "https://" + plain.Listener.Addr().String(),
	} {
		err := start(t, &engine.Engine{}, config(t, address))
		if !errors.Is(err, engine.ErrRelayMapUntrusted) || errors.Is(err, engine.ErrRelayMapUnreachable) {
			t.Errorf("%s: %v, want ErrRelayMapUntrusted alone", name, err)
		}
	}
}
