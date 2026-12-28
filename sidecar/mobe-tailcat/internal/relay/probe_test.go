package relay

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"os"
	"os/exec"
	"slices"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"tailscale.com/derp"
	"tailscale.com/derp/derphttp"
	"tailscale.com/derp/derpserver"
	"tailscale.com/net/netmon"
	"tailscale.com/net/stun"
	"tailscale.com/tailcfg"
	"tailscale.com/types/key"
	"tailscale.com/types/logger"
)

type testEndpoint struct {
	peer   *testEndpoint
	public key.NodePublic
	fault  string
	packet derp.ReceivedMessage
}

func (e *testEndpoint) Send(dst key.NodePublic, data []byte) error {
	if dst != e.peer.public {
		return io.ErrUnexpectedEOF
	}
	p := derp.ReceivedPacket{Source: e.public, Data: bytes.Clone(data)}
	switch e.fault {
	case "drop":
		return nil
	case "source":
		p.Source = dst
	case "data":
		p.Data[0] ^= 1
	}
	e.peer.packet = p
	return nil
}

func (e *testEndpoint) Recv() (derp.ReceivedMessage, error) {
	p := e.packet
	e.packet = nil
	if p == nil {
		return nil, io.EOF
	}
	return p, nil
}

func TestBothDirectionsRequireMatchingPackets(t *testing.T) {
	peers := [2]key.NodePublic{key.NewNode().Public(), key.NewNode().Public()}
	for i := range peers {
		for _, fault := range []string{"", "drop", "source", "data"} {
			a, b := &testEndpoint{public: peers[0]}, &testEndpoint{public: peers[1]}
			a.peer, b.peer = b, a
			[2]*testEndpoint{a, b}[i].fault = fault
			err := exchange(t.Context(), [2]packetClient{a, b}, peers)
			if (err == nil) != (fault == "") {
				t.Fatalf("sender %d fault %q: %v", i, fault, err)
			}
		}
	}
}

func TestIPv6RegionRegistration(t *testing.T) {
	relay := derpserver.New(key.NewNode(), logger.Discard)
	defer relay.Close()
	server := httptest.NewTLSServer(derpserver.Handler(relay))
	defer server.Close()
	local := server.Listener.Addr().String()
	ctx, cancel := context.WithTimeout(t.Context(), 8*time.Second)
	defer cancel()
	sum := sha256.Sum256(server.Certificate().Raw)
	pin := hex.EncodeToString(sum[:])
	for _, address := range []string{"[2001:db8::1]:443", "[2001:db8::1]:8443"} {
		region, err := (Config{Address: address, CertSHA256: pin}).Region()
		if err != nil {
			t.Fatal(err)
		}
		client := derphttp.NewRegionClient(key.NewNode(), logger.Discard, netmon.NewStatic(), func() *tailcfg.DERPRegion { return region })
		defer client.Close()
		stop := context.AfterFunc(ctx, func() { client.Close() })
		defer stop()
		client.SetURLDialer(func(ctx context.Context, network, target string) (net.Conn, error) {
			if network != "tcp6" || target != address {
				return nil, errInvalid
			}
			return (&net.Dialer{}).DialContext(ctx, "tcp4", local)
		})
		if err := client.Connect(ctx); err != nil {
			t.Fatal(err)
		}
		message, err := client.Recv()
		if _, ok := message.(derp.ServerInfoMessage); !ok || err != nil {
			t.Fatalf("registration %s: %v", address, err)
		}
	}
}

func TestCancelDuringRegistration(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
	defer cancel()
	var reached atomic.Bool
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		reached.Store(true)
		cancel()
		w.WriteHeader(http.StatusForbidden)
	}))
	defer server.Close()
	cfg, err := probe(ctx, server.Listener.Addr().String())
	if !reached.Load() || cfg != nil || err != errUnreachable {
		t.Fatalf("registration cancellation: reached=%v, error=%v", reached.Load(), err)
	}
}

type diagnosticInput struct{ io.Reader }

func (d diagnosticInput) Read(p []byte) (int, error) {
	log.Print("dependency diagnostic for example.com")
	return d.Reader.Read(p)
}

func TestRelayRefusesUnsafeEnvironment(t *testing.T) {
	cfg := Config{Address: "127.0.0.1:443"}
	if _, err := cfg.ForwardRegion(); err != nil {
		t.Fatal("expected usable initial relay policy")
	}
	for _, name := range []string{"TS_DEBUG_USE_DERP_HTTP", "TS_DEBUG_DERP_WS_CLIENT", "TS_DEBUG_ADDR", "SSLKEYLOGFILE"} {
		t.Run(name, func(t *testing.T) {
			t.Setenv(name, "1")
			if region, err := cfg.ForwardRegion(); region != nil || err != errUnreachable {
				t.Fatal("forward accepted unsafe environment")
			}
			if result, err := probe(t.Context(), cfg.Address); result != nil || err != errUnreachable {
				t.Fatal("probe accepted unsafe environment")
			}
		})
	}
}

func TestProbeProxyPolicy(t *testing.T) {
	if os.Getenv("RELAY_PROBE_CHILD") == "1" {
		os.Exit(Run(t.Context(), diagnosticInput{os.Stdin}, os.Stdout))
	}
	target := httptest.NewTLSServer(http.NotFoundHandler())
	defer target.Close()
	var requests atomic.Int32
	tunnel := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		requests.Add(1)
		if r.Method != "CONNECT" || r.Host != "example.com:443" {
			w.WriteHeader(http.StatusForbidden)
			return
		}
		up, err := net.DialTimeout("tcp", target.Listener.Addr().String(), time.Second)
		if err != nil {
			w.WriteHeader(http.StatusBadGateway)
			return
		}
		defer up.Close()
		down, _, err := w.(http.Hijacker).Hijack()
		if err != nil {
			return
		}
		defer down.Close()
		if _, err = io.WriteString(down, "HTTP/1.1 200 OK\r\n\r\n"); err != nil {
			return
		}
		go io.Copy(up, down)
		io.Copy(down, up)
	}))
	defer tunnel.Close()
	local := target.Listener.Addr().String()
	for _, tc := range []struct {
		name, route, proxy, addr string
		hits                     int32
		want                     error
	}{
		{"proxy only", tunnel.URL, tunnel.URL, "example.com:443", 2, errForward},
		{"denied", tunnel.URL, tunnel.URL, "denied.invalid:443", 1, errUnreachable},
		{"invalid policy", "direct", tunnel.URL, "example.com:443", 0, errUnreachable},
		{"proxy TLS", target.URL, target.URL, "example.com:443", 0, errUnreachable},
		{"IPv6 default port via proxy", tunnel.URL, tunnel.URL, "[2001:db8::1]:443", 0, errUnreachable},
		{"direct", "direct", "", local, 0, errForward},
	} {
		t.Run(tc.name, func(t *testing.T) {
			requests.Store(0)
			ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
			defer cancel()
			cmd := exec.CommandContext(ctx, os.Args[0], "-test.run=^TestProbeProxyPolicy$")
			cmd.Env = []string{"RELAY_PROBE_CHILD=1", "MOBE_PROXY=" + tc.route, "HTTP_PROXY=" + tc.proxy, "HTTPS_PROXY=" + tc.proxy}
			cmd.Stdin = strings.NewReader(`{"address":"` + tc.addr + `"}`)
			var out, diagnostics bytes.Buffer
			cmd.Stdout, cmd.Stderr = &out, &diagnostics
			err := cmd.Run()
			if err == nil || cmd.ProcessState == nil || cmd.ProcessState.ExitCode() != 1 || diagnostics.Len() != 0 || out.String() != `{"ok":false,"error":"`+tc.want.Error()+`"}`+"\n" || requests.Load() != tc.hits {
				t.Fatalf("exit %v, stdout %q, stderr bytes %d, CONNECT count %d", err, out.String(), diagnostics.Len(), requests.Load())
			}
		})
	}
}

func TestSelfSignedCertificatePolicy(t *testing.T) {
	server := httptest.NewTLSServer(http.NotFoundHandler())
	defer server.Close()
	leaf := server.Certificate()
	sum := sha256.Sum256(leaf.Raw)
	for _, host := range []string{"example.com", "203.0.113.10"} {
		got, err := selfSignedPin(leaf, host)
		if err != nil || got != hex.EncodeToString(sum[:]) {
			t.Fatalf("unexpected pin for %s: %v", host, err)
		}
	}
	if _, err := selfSignedPin(leaf, "wrong.invalid"); err != errCertificate {
		t.Fatal("accepted a mismatched DNS name")
	}
	expired := *leaf
	expired.NotAfter = time.Now().Add(-time.Hour)
	if _, err := selfSignedPin(&expired, "127.0.0.1"); err != errCertificate {
		t.Fatal("accepted an expired certificate")
	}
	invalid := *leaf
	invalid.Signature = nil
	if _, err := selfSignedPin(&invalid, "127.0.0.1"); err != errCertificate {
		t.Fatal("accepted a certificate without a valid self-signature")
	}
}

func TestHTTPSAloneIsNotForwarding(t *testing.T) {
	server := httptest.NewTLSServer(http.NotFoundHandler())
	defer server.Close()
	addr := strings.TrimPrefix(server.URL, "https://")
	cfg, err := probe(t.Context(), addr)
	if cfg != nil || err != errForward {
		t.Fatalf("plain HTTPS must not produce a usable relay: %v", err)
	}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if cfg, err := probe(ctx, addr); cfg != nil || err != errUnreachable {
		t.Fatal("a cancelled probe returned a relay")
	}
}

func TestProbeStopsOnBlockedHandshake(t *testing.T) {
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	ctx, cancel := context.WithTimeout(t.Context(), 250*time.Millisecond)
	defer cancel()
	if cfg, err := probe(ctx, listener.Addr().String()); cfg != nil || err != errUnreachable || ctx.Err() == nil {
		t.Fatalf("expected a bounded handshake failure: %v", err)
	}
}

func TestOptionalSTUNOrder(t *testing.T) {
	for _, tc := range []struct {
		port, respondsOn, want int
		calls                  []string
	}{
		{443, 1, 3478, []string{"localhost:3478"}},
		{443, 2, 443, []string{"localhost:3478", "localhost:443"}},
		{443, 0, 0, []string{"localhost:3478", "localhost:443"}},
		{3478, 0, 0, []string{"localhost:3478"}},
	} {
		var calls []string
		port := stunPort(t.Context(), "localhost", tc.port, func(_ context.Context, address string) bool {
			calls = append(calls, address)
			return len(calls) == tc.respondsOn
		})
		if port != tc.want || !slices.Equal(calls, tc.calls) {
			t.Fatalf("got port %d and probes %v", port, calls)
		}
	}
}

func TestSTUNRequiresMatchingTransaction(t *testing.T) {
	for _, match := range []bool{true, false} {
		listener, err := net.ListenUDP("udp4", net.UDPAddrFromAddrPort(netip.MustParseAddrPort("127.0.0.1:0")))
		if err != nil {
			t.Fatal(err)
		}
		defer listener.Close()
		done := make(chan error, 1)
		go func() {
			var packet [1024]byte
			n, peer, err := listener.ReadFromUDPAddrPort(packet[:])
			if err != nil {
				done <- err
				return
			}
			id, err := stun.ParseBindingRequest(packet[:n])
			if err == nil {
				wrong := id
				wrong[0] ^= 1
				_, err = listener.WriteToUDPAddrPort(stun.Response(wrong, peer), peer)
				if match && err == nil {
					_, err = listener.WriteToUDPAddrPort(stun.Response(id, peer), peer)
				}
			}
			done <- err
		}()
		got := responds(t.Context(), listener.LocalAddr().String())
		listener.Close()
		if err := <-done; err != nil || got != match {
			t.Fatalf("response accepted=%v, want %v, server error %v", got, match, err)
		}
	}
}
