// Decision record: keep all traffic on a local relay and use a fresh client
// for the offline probe, so preexisting stream state cannot fake success.
// Close that probe after checking Server.Close so the client cannot mask a
// server shutdown regression in the shared WireGuard engine.
package closecheck

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http/httptest"
	"os"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/tailscale/tailcat"
	"tailscale.com/derp/derpserver"
	"tailscale.com/envknob"
	"tailscale.com/tailcfg"
	"tailscale.com/types/key"
)

func localRelay(t *testing.T, addr string, private key.NodePrivate) (*httptest.Server, *derpserver.Server) {
	t.Helper()
	listener, err := net.Listen("tcp4", addr)
	if err != nil {
		t.Fatal(err)
	}
	relay := derpserver.New(private, func(string, ...any) {})
	http := httptest.NewUnstartedServer(derpserver.Handler(relay))
	_ = http.Listener.Close()
	http.Listener = listener
	http.StartTLS()
	t.Cleanup(http.Close)
	t.Cleanup(func() { _ = relay.Close() })
	return http, relay
}

func relayTraffic(t *testing.T, relay *derpserver.Server) int {
	t.Helper()
	var metrics map[string]json.RawMessage
	if err := json.Unmarshal([]byte(relay.ExpVar(false).String()), &metrics); err != nil {
		t.Fatal(err)
	}
	var sent int
	if err := json.Unmarshal(metrics["packets_sent"], &sent); err != nil {
		t.Fatal(err)
	}
	return sent
}

func exchange(conn net.Conn, send, expect string, first bool) error {
	defer conn.Close()
	if err := conn.SetDeadline(time.Now().Add(8 * time.Second)); err != nil {
		return err
	}
	write := func() error {
		if _, err := io.WriteString(conn, send); err != nil {
			return err
		}
		half, ok := conn.(interface{ CloseWrite() error })
		if !ok {
			return fmt.Errorf("no CloseWrite")
		}
		return half.CloseWrite()
	}
	if first {
		if err := write(); err != nil {
			return err
		}
	}
	got, err := io.ReadAll(conn)
	if err != nil || string(got) != expect {
		return fmt.Errorf("response through EOF: got %q, want %q, read error %v", got, expect, err)
	}
	if !first {
		return write()
	}
	return nil
}

func TestPublicServerCloseRelayRestart(t *testing.T) {
	mode := os.Getenv(closeProbeMode)
	if mode == "" {
		for _, scenario := range []string{"restored-rogue", "restored-no-rogue", "stopped-rogue"} {
			t.Run(scenario, func(t *testing.T) {
				runCloseProbe(t, "TestPublicServerCloseRelayRestart", scenario, 50*time.Second)
			})
		}
		return
	}
	envknob.SetenvForTest(t, "IN_TS_TEST", "true")
	envknob.SetenvForTest(t, "TS_DEBUG_ALWAYS_USE_DERP", "true")
	relayKey, clientKey, offlineKey := key.NewNode(), key.NewNode(), key.NewNode()
	http, relay := localRelay(t, "127.0.0.1:0", relayKey)
	addr := http.Listener.Addr().String()
	var udpRebinds atomic.Int64
	rogueChecked := make(chan struct{}, 1)
	server := &tailcat.Server{
		Region: &tailcfg.DERPRegion{RegionID: 901, RegionCode: "local", Nodes: []*tailcfg.DERPNode{{
			Name: "local-1", RegionID: 901, HostName: "127.0.0.1", IPv4: "127.0.0.1", IPv6: "none",
			DERPPort: http.Listener.Addr().(*net.TCPAddr).Port, STUNPort: -1, InsecureForTests: true,
		}}},
		Logf: func(format string, _ ...any) {
			if strings.HasPrefix(format, "Rebind; defIf=") {
				udpRebinds.Add(1)
			}
		},
		AllowClient: func(candidate key.NodePublic) bool {
			if candidate == clientKey.Public() || candidate == offlineKey.Public() {
				return true
			}
			select {
			case rogueChecked <- struct{}{}:
			default:
			}
			return false
		},
	}
	if err := server.Start(); err != nil {
		t.Fatal(err)
	}
	ln, err := server.Listen(context.Background(), "tcp", ":18091")
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	var serverReaders map[string]struct{}
	waitFor(t, "exactly two initially parked server UDP receivers", func() bool {
		serverReaders = udpReaders()
		return len(serverReaders) == 2
	})
	initialRebinds := udpRebinds.Load()
	t.Cleanup(func() {
		if t.Failed() {
			t.Logf("server UDP socket rebinds: %d at reader startup, %d at test end", initialRebinds, udpRebinds.Load())
		}
	})
	newClient := func(k key.NodePrivate) *tailcat.Client {
		return &tailcat.Client{Key: k, Server: server.TailcatAddr(), Logf: func(string, ...any) {}}
	}
	ping := func(c *tailcat.Client, timeout time.Duration) error {
		ctx, cancel := context.WithTimeout(context.Background(), timeout)
		defer cancel()
		_, err := c.Ping(ctx)
		return err
	}
	client := newClient(clientKey)
	round := func() {
		t.Helper()
		result := make(chan error, 1)
		go func() {
			conn, err := ln.Accept()
			if err == nil {
				if peer, ok := server.PeerKey(conn.RemoteAddr()); !ok || peer != clientKey.Public() {
					conn.Close()
					err = fmt.Errorf("wrong peer")
				} else {
					err = exchange(conn, "response", "request", false)
				}
			}
			result <- err
		}()
		ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
		defer cancel()
		conn, err := client.DialTCPPort(ctx, 18091)
		if err != nil {
			t.Fatal(err)
		}
		if err := exchange(conn, "request", "response", true); err != nil {
			t.Fatal(err)
		}
		select {
		case err := <-result:
			if err != nil {
				t.Fatal(err)
			}
		case <-ctx.Done():
			t.Fatal(ctx.Err())
		}
	}
	before := relayTraffic(t, relay)
	round()
	if after := relayTraffic(t, relay); after <= before {
		t.Fatalf("no DERP packets sent during exchange: %d -> %d", before, after)
	}
	t.Log("initial authenticated bidirectional stream over DERP + both CloseWrite/EOF passed")
	if mode != "restored-no-rogue" {
		rogue := newClient(key.NewNode())
		if err := ping(rogue, 3*time.Second); err == nil {
			t.Fatal("rogue admitted")
		}
		select {
		case <-rogueChecked:
		default:
			t.Fatal("no observed rogue admission decision")
		}
		if err := rogue.Close(); err != nil {
			t.Fatal(err)
		}
		t.Log("rogue rejected and closed")
	}
	const authorizedPingTimeout = 5 * time.Second
	online := newClient(offlineKey)
	if err := ping(online, authorizedPingTimeout); err != nil {
		t.Fatalf("authorized Ping with relay online: %v", err)
	}
	if err := online.Close(); err != nil {
		t.Fatal(err)
	}
	t.Log("fresh authorized client Ping succeeded with relay online")
	if err := relay.Close(); err != nil {
		t.Fatal(err)
	}
	http.Close()
	if conn, err := net.DialTimeout("tcp4", addr, time.Second); err == nil {
		conn.Close()
		t.Fatal("stopped relay still listening")
	}
	offline := newClient(offlineKey)
	if err := ping(offline, authorizedPingTimeout); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("authorized Ping with relay offline: want deadline exceeded, got %v", err)
	}
	t.Log("stopped relay inaccessible; a fresh client with the same authorized key reached the Ping deadline")
	if mode != "stopped-rogue" {
		_, relay = localRelay(t, addr, relayKey)
		round()
		sent := relayTraffic(t, relay)
		if sent == 0 {
			t.Fatal("restored relay forwarded no packets")
		}
		t.Logf("same client reconnected to same relay address and exchanged a second authenticated stream: %d DERP packets sent", sent)
	}
	if err := ln.Close(); err != nil {
		t.Fatal(err)
	}
	waitFor(t, "server UDP sockets rebound after startup and both original receivers parked", func() bool {
		if udpRebinds.Load() <= initialRebinds {
			return false
		}
		parked := udpReaders()
		for id := range serverReaders {
			if _, ok := parked[id]; !ok {
				return false
			}
		}
		return true
	})
	t.Logf("calling Server.Close after UDP rebind with two original UDP receivers parked; completed socket rebinds=%d", udpRebinds.Load())
	if err := server.Close(); err != nil {
		t.Fatal(err)
	}
	waitFor(t, "both original server UDP receiver goroutines to exit", func() bool {
		live := "\n" + stacks()
		for id := range serverReaders {
			if strings.Contains(live, "\ngoroutine "+id+" ") {
				return false
			}
		}
		return true
	})
	t.Log("Server.Close returned; both original UDP receiver goroutines exited")
	if err := offline.Close(); err != nil {
		t.Fatal(err)
	}
	if err := client.Close(); err != nil {
		t.Fatal(err)
	}
	if n := strings.Count(stacks(), "(*Device).RoutineReceiveIncoming("); n != 0 {
		t.Fatalf("%d WireGuard receive loops survived", n)
	}
	t.Log("Server.Close returned; zero surviving WireGuard receive loops")
}
