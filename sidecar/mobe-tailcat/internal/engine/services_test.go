// TestDownClosesIdleOrdinaryConnections checks that established exposed
// streams receive EOF when Down shuts off the server.
// TestDownSharesDrainDeadline keeps an inbound stream on a live relay and
// cuts the shared relay of four established outbound streams before Down.
// It checks the whole stop duration and EOF on the reachable stream.
package engine

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/tailscale/tailcat"
	"tailscale.com/types/key"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/labrelay"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/mobilefixture"
)

type temporaryAcceptError struct{}

func (temporaryAcceptError) Error() string   { return "temporary accept failure" }
func (temporaryAcceptError) Timeout() bool   { return false }
func (temporaryAcceptError) Temporary() bool { return true }

type acceptResult struct {
	conn net.Conn
	err  error
}

type scriptedServiceListener struct {
	results chan acceptResult
	closed  chan struct{}
	once    sync.Once
}

func newScriptedServiceListener(capacity int) *scriptedServiceListener {
	return &scriptedServiceListener{
		results: make(chan acceptResult, capacity),
		closed:  make(chan struct{}),
	}
}

func (l *scriptedServiceListener) Accept() (net.Conn, error) {
	select {
	case result := <-l.results:
		return result.conn, result.err
	case <-l.closed:
		return nil, net.ErrClosed
	}
}

func (l *scriptedServiceListener) Close() error {
	l.once.Do(func() { close(l.closed) })
	return nil
}

func (l *scriptedServiceListener) Addr() net.Addr {
	return &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)}
}

func serviceAcceptFixture(listener net.Listener) (*Engine, *mappedService, context.Context, context.CancelFunc) {
	ctx, cancel := context.WithCancel(context.Background())
	service := &mappedService{
		request:  ServiceRequest{Name: "capped", RemotePort: 18080},
		mapping:  ServiceMapping{Name: "capped", LastDialState: "unknown"},
		listener: listener,
		pairs:    make(map[*connPair]struct{}),
	}
	engine := &Engine{up: true, services: map[string]*mappedService{"capped": service}}
	return engine, service, ctx, cancel
}

func TestServiceAcceptRetriesTemporaryError(t *testing.T) {
	listener := newScriptedServiceListener(2)
	listener.results <- acceptResult{err: temporaryAcceptError{}}
	local, remote := net.Pipe()
	defer remote.Close()
	listener.results <- acceptResult{conn: local}
	client, service, ctx, cancel := serviceAcceptFixture(listener)
	started := make(chan struct{}, 1)
	client.serviceDialStartedForTest = func(string) { started <- struct{}{} }
	client.wg.Add(1)
	go client.acceptService(ctx, service)
	select {
	case <-started:
	case <-time.After(time.Second):
		t.Fatal("temporary accept error stopped the service listener")
	}
	cancel()
	_ = listener.Close()
	client.wg.Wait()
}

func TestServiceAcceptFatalErrorMarksStatusFailed(t *testing.T) {
	listener := newScriptedServiceListener(1)
	listener.results <- acceptResult{err: errors.New("fatal accept failure")}
	client, service, ctx, cancel := serviceAcceptFixture(listener)
	defer cancel()
	client.wg.Add(1)
	client.acceptService(ctx, service)

	status, err := client.ServiceStatus()
	if err != nil {
		t.Fatal(err)
	}
	if len(status) != 1 || status[0].LastDialState != "error" ||
		status[0].LastError == nil || *status[0].LastError != "service listener failed" {
		t.Fatalf("fatal accept error was not reflected in status: %+v", status)
	}
}

func TestServiceConcurrentConnectionCap(t *testing.T) {
	const expectedCap = 64
	listener := newScriptedServiceListener(expectedCap + 1)
	remotes := make([]net.Conn, 0, expectedCap+1)
	for range expectedCap + 1 {
		local, remote := net.Pipe()
		listener.results <- acceptResult{conn: local}
		remotes = append(remotes, remote)
	}
	client, service, ctx, cancel := serviceAcceptFixture(listener)
	started := make(chan struct{}, expectedCap+1)
	release := make(chan struct{})
	client.serviceDialStartedForTest = func(string) {
		started <- struct{}{}
		<-release
	}
	client.wg.Add(1)
	go client.acceptService(ctx, service)

	count := 0
	deadline := time.After(250 * time.Millisecond)
collect:
	for {
		select {
		case <-started:
			count++
			if count > expectedCap {
				break collect
			}
		case <-deadline:
			break collect
		}
	}
	if count != expectedCap {
		t.Fatalf("concurrent handlers = %d, want documented cap %d", count, expectedCap)
	}

	cancel()
	_ = listener.Close()
	close(release)
	for _, remote := range remotes {
		_ = remote.Close()
	}
	client.wg.Wait()
}

func TestServiceFixedPortConflictAndPeerNamespace(t *testing.T) {
	relay := labrelay.Start(t)
	dir := t.TempDir()
	keyA, materialA := writeKeyFile(t, dir, "namespace-a.key")
	keyB, materialB := writeKeyFile(t, dir, "namespace-b.key")
	server := &Engine{}
	if _, _, err := server.Up(context.Background(), upConfig(
		keyA, filepath.Join(dir, "namespace-a.addr"), relay,
		[]string{derivedClientPublic(t, materialB, materialA)}, false, "tcp:"+echoServer(t),
	)); err != nil {
		t.Fatal(err)
	}
	defer server.Down()
	client := &Engine{}
	if _, _, err := client.Up(context.Background(), upConfig(
		keyB, filepath.Join(dir, "namespace-b.addr"), relay, nil, false, "",
	)); err != nil {
		t.Fatal(err)
	}
	defer client.Down()
	address := readAddress(t, filepath.Join(dir, "namespace-a.addr"))
	if _, err := client.MapPeer("same-name", address, 7447, "tcp:127.0.0.1:0"); err != nil {
		t.Fatal(err)
	}

	reserved, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	port := reserved.Addr().(*net.TCPAddr).Port
	request := ServiceRequest{
		Name: "same-name", DeviceID: "namespace-a", Address: address,
		ServerPublic: materialA.ServerPublic().String(), RemotePort: 7447,
		RecordGeneration: 1, LocalPort: port,
	}
	if _, err := client.MapService(request); !errors.Is(err, ErrPortInUse) {
		t.Fatalf("fixed port conflict = %v, want ErrPortInUse", err)
	}
	_ = reserved.Close()
	mapping, err := client.MapService(request)
	if err != nil || mapping.LocalPort != port {
		t.Fatalf("fixed map = %+v, %v", mapping, err)
	}
	_, _, _, peers, _ := client.Status()
	services, statusErr := client.ServiceStatus()
	if statusErr != nil || len(peers) != 1 || len(services) != 1 {
		t.Fatalf("peer/service namespaces mixed: peers=%+v services=%+v error=%v", peers, services, statusErr)
	}
}

func TestDownCancelsInflightServiceDial(t *testing.T) {
	relay := labrelay.Start(t)
	dir := t.TempDir()
	keyA, materialA := writeKeyFile(t, dir, "cancel-a.key")
	keyB, materialB := writeKeyFile(t, dir, "cancel-b.key")
	server := &Engine{}
	if _, _, err := server.Up(context.Background(), upConfig(
		keyA, filepath.Join(dir, "cancel-a.addr"), relay,
		[]string{derivedClientPublic(t, materialB, materialA)}, false, "",
	)); err != nil {
		t.Fatal(err)
	}
	defer server.Down()
	client := &Engine{}
	started := make(chan struct{}, 1)
	client.serviceDialStartedForTest = func(string) { started <- struct{}{} }
	if _, _, err := client.Up(context.Background(), upConfig(
		keyB, filepath.Join(dir, "cancel-b.addr"), relay, nil, false, "",
	)); err != nil {
		t.Fatal(err)
	}
	mapping, err := client.MapService(ServiceRequest{
		Name: "cancel", DeviceID: "cancel-a",
		Address:      readAddress(t, filepath.Join(dir, "cancel-a.addr")),
		ServerPublic: materialA.ServerPublic().String(), RemotePort: 18087,
		RecordGeneration: 1,
	})
	if err != nil {
		t.Fatal(err)
	}
	conn, err := net.DialTimeout("tcp", "127.0.0.1:"+itoa(mapping.LocalPort), 2*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	select {
	case <-started:
	case <-time.After(5 * time.Second):
		t.Fatal("service dial did not start")
	}
	done := make(chan struct{})
	go func() {
		client.Down()
		close(done)
	}()
	select {
	case <-done:
	case <-time.After(3 * time.Second):
		t.Fatal("Down did not cancel the admitted dial within the bound")
	}
}

func TestServiceMapDataPlaneObservationAndUnmap(t *testing.T) {
	relay := labrelay.Start(t)
	dir := t.TempDir()
	keyA, materialA := writeKeyFile(t, dir, "service-a.key")
	keyB, materialB := writeKeyFile(t, dir, "client-b.key")

	server := &Engine{}
	if _, _, err := server.Up(context.Background(), upConfig(
		keyA, filepath.Join(dir, "service-a.addr"), relay,
		[]string{derivedClientPublic(t, materialB, materialA)}, false, "",
	)); err != nil {
		t.Fatal(err)
	}
	defer server.Down()
	if _, err := server.Expose(context.Background(), Exposure{
		Port: 18081, Target: "tcp:" + echoServer(t), ProxyProtocol: "",
	}); err != nil {
		t.Fatal(err)
	}

	client := &Engine{}
	if _, _, err := client.Up(context.Background(), upConfig(
		keyB, filepath.Join(dir, "client-b.addr"), relay, nil, false, "",
	)); err != nil {
		t.Fatal(err)
	}
	defer client.Down()

	req := ServiceRequest{
		Name: "api", DeviceID: "service-a",
		Address:      readAddress(t, filepath.Join(dir, "service-a.addr")),
		ServerPublic: materialA.ServerPublic().String(), RemotePort: 18081,
		RecordGeneration: 3, LocalPort: 0,
	}
	mapping, err := client.MapService(req)
	if err != nil {
		t.Fatalf("map service: %v", err)
	}
	if mapping.LocalPort < 1024 || mapping.Path != "unknown" ||
		mapping.LastDialState != "unknown" || mapping.ActiveConnections != 0 {
		t.Fatalf("fresh mapping is not honest: %+v", mapping)
	}
	again, err := client.MapService(req)
	if err != nil || again.LocalPort != mapping.LocalPort {
		t.Fatalf("idempotent map = %+v, %v", again, err)
	}

	poll(t, 30*time.Second, "service echo", func() bool {
		return echoRoundTrip(mapping.LocalPort, "service-bytes\n\ndata: x\n", 5*time.Second) == nil
	})
	status, err := client.ServiceStatus()
	if err != nil {
		t.Fatal(err)
	}
	if len(status) != 1 || status[0].Name != "api" ||
		status[0].LastDialState != "ok" || status[0].LastDialMs == nil {
		t.Fatalf("service status after dial = %+v", status)
	}

	removed, err := client.UnmapService("api")
	if err != nil || !removed {
		t.Fatalf("unmap service = %v, %v", removed, err)
	}
	removed, err = client.UnmapService("api")
	if err != nil || removed {
		t.Fatalf("idempotent absent unmap = %v, %v", removed, err)
	}
	if err := echoRoundTrip(mapping.LocalPort, "closed", 500*time.Millisecond); err == nil {
		t.Fatal("service listener survived unmap")
	}
}

func TestServiceValidationConflictsAndRetainedDialError(t *testing.T) {
	relay := labrelay.Start(t)
	dir := t.TempDir()
	keyA, materialA := writeKeyFile(t, dir, "service-a.key")
	keyB, materialB := writeKeyFile(t, dir, "client-b.key")

	server := &Engine{}
	if _, _, err := server.Up(context.Background(), upConfig(
		keyA, filepath.Join(dir, "service-a.addr"), relay,
		[]string{derivedClientPublic(t, materialB, materialA)}, false, "",
	)); err != nil {
		t.Fatal(err)
	}
	defer server.Down()
	client := &Engine{}
	if _, _, err := client.Up(context.Background(), upConfig(
		keyB, filepath.Join(dir, "client-b.addr"), relay, nil, false, "",
	)); err != nil {
		t.Fatal(err)
	}
	defer client.Down()

	request := ServiceRequest{
		Name: "api", DeviceID: "service-a",
		Address:      readAddress(t, filepath.Join(dir, "service-a.addr")),
		ServerPublic: materialA.ServerPublic().String(), RemotePort: 18082,
		RecordGeneration: 1, LocalPort: 0,
	}
	badPin := request
	badPin.ServerPublic = materialB.ServerPublic().String()
	if _, err := client.MapService(badPin); !errors.Is(err, ErrBadInput) || strings.Contains(err.Error(), badPin.Address) {
		t.Fatalf("key mismatch = %v; want fixed safe bad input", err)
	}
	mapped, err := client.MapService(request)
	if err != nil {
		t.Fatal(err)
	}
	changed := request
	changed.RemotePort++
	if _, err := client.MapService(changed); !errors.Is(err, ErrBadInput) {
		t.Fatalf("changed binding replaced without unmap: %v", err)
	}

	if err := echoRoundTrip(mapped.LocalPort, "upstream-down", 8*time.Second); err == nil {
		t.Fatal("unexpected dial success without remote exposure")
	}
	statuses, err := client.ServiceStatus()
	if err != nil {
		t.Fatal(err)
	}
	status := statuses[0]
	if status.LastDialState != "error" || status.LastError == nil ||
		status.LastErrorAtMs == nil || status.LastDialMs == nil {
		t.Fatalf("dial failure not retained: %+v", status)
	}
	if strings.Contains(*status.LastError, request.Address) {
		t.Fatal("status leaked private address")
	}

	if _, err := server.Expose(context.Background(), Exposure{
		Port: 18082, Target: "tcp:" + echoServer(t), ProxyProtocol: "",
	}); err != nil {
		t.Fatal(err)
	}
	poll(t, 30*time.Second, "service recovery", func() bool {
		return echoRoundTrip(mapped.LocalPort, "recovered", 5*time.Second) == nil
	})
	statuses, err = client.ServiceStatus()
	if err != nil {
		t.Fatal(err)
	}
	status = statuses[0]
	if status.LastDialState != "ok" || status.LastError == nil {
		t.Fatalf("success must retain historical failure: %+v", status)
	}
}

func freeTCPPort(t *testing.T) int {
	t.Helper()
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	port := listener.Addr().(*net.TCPAddr).Port
	_ = listener.Close()
	return port
}

func TestValidInboundTarget(t *testing.T) {
	for _, target := range []string{
		"", "unix:/a/zenoh.sock", "tcp:127.0.0.1:1", "tcp:127.0.0.1:65535",
	} {
		if !validInboundTarget(target) {
			t.Fatalf("refused valid inbound target %q", target)
		}
	}
	for _, target := range []string{
		"unix:relative.sock", "tcp:0.0.0.0:7443", "tcp:192.168.1.2:7443",
		"tcp:127.0.0.2:7443", "tcp:[::1]:7443", "tcp:localhost:7443",
		"tcp:127.0.0.1:0", "tcp:127.0.0.1:65536", "127.0.0.1:7443",
		"tcp/127.0.0.1:7443",
	} {
		if validInboundTarget(target) {
			t.Fatalf("accepted unsafe inbound target %q", target)
		}
	}
}

func TestMembershipUpAcceptsLoopbackTCPInbound(t *testing.T) {
	relay := labrelay.Start(t)
	dir := t.TempDir()
	keyFile, _ := writeKeyFile(t, dir, "membership.key")
	echo := echoServer(t)
	cfg := upConfig(
		keyFile, filepath.Join(dir, "membership.addr"), relay,
		nil, false, "tcp:"+echo,
	)
	cfg.MembershipStore = filepath.Join(dir, "private", "membership.json")
	cfg.ControlPort = freeTCPPort(t)
	cfg.Owner = "tester"
	cfg.DeviceID = "node-a"

	engine := &Engine{}
	if _, _, err := engine.Up(context.Background(), cfg); err != nil {
		t.Fatalf("membership up with loopback TCP inbound: %v", err)
	}
	engine.Down()
}

func TestMembershipUpRejectsUnsafeInboundBeforeDeviceFiles(t *testing.T) {
	for _, target := range []string{
		"", "tcp:0.0.0.0:7443", "tcp:192.168.1.2:7443", "unix:relative.sock",
	} {
		cfg := UpConfig{
			KeyFile: "/absent.key", MembershipStore: "/absent-membership.json",
			InboundTarget: target, PeerPort: 7447, AddressFile: "/absent.addr",
		}
		if _, _, err := (&Engine{}).Up(context.Background(), cfg); !errors.Is(err, ErrBadInput) {
			t.Fatalf("inbound %q = %v, want ErrBadInput", target, err)
		}
	}
}

func TestMobileExposeWithMembershipDeliversProxyV2AndEnforcesGuards(t *testing.T) {
	target := os.Getenv("TEST_TAILCAT_MOBILE_TARGET")
	if target == "" {
		tryMobileExposureChild(t)
		return
	}
	otherTarget := os.Getenv("TEST_TAILCAT_MOBILE_OTHER_TARGET")
	relay := labrelay.Start(t)
	dir := t.TempDir()
	keyFile, serverMat := writeKeyFile(t, dir, "server.key")
	_, mobileMat := writeKeyFile(t, dir, "mobile.key")
	echo := echoServer(t)

	cfg := upConfig(keyFile, filepath.Join(dir, "server.addr"), relay, nil, false, "tcp:"+echo)
	cfg.MembershipStore = filepath.Join(dir, "private", "membership.json")
	cfg.PeerPort, cfg.ControlPort, cfg.Owner, cfg.DeviceID = 7447, 7448, "alice", "desktop-a"
	srv := &Engine{}
	if _, _, err := srv.Up(context.Background(), cfg); err != nil {
		t.Fatalf("membership up: %v", err)
	}
	defer srv.Down()

	if _, err := srv.MobileExpose(t.Context(), 7449, "tcp:127.0.0.1:8080"); !errors.Is(err, ErrBadInput) {
		t.Fatalf("tcp target = %v, want ErrBadInput", err)
	}
	if _, err := srv.Expose(t.Context(), Exposure{Port: 7450, Target: target, Admission: "allow"}); !errors.Is(err, ErrBadInput) {
		t.Fatalf("ordinary exposure of mobile target = %v, want ErrBadInput", err)
	}
	for _, port := range []int{7447, 7448} {
		if _, err := srv.MobileExpose(t.Context(), port, target); !errors.Is(err, ErrPortInUse) {
			t.Fatalf("port %d collision = %v, want ErrPortInUse", port, err)
		}
	}
	got, err := srv.MobileExpose(t.Context(), 7449, target)
	if err != nil || got.Port != 7449 || got.Target != target || got.ProxyProtocol != "v2" {
		t.Fatalf("MobileExpose(7449) = %+v, %v", got, err)
	}
	if _, err := srv.MobileExpose(t.Context(), 7449, target); err != nil {
		t.Fatalf("idempotent MobileExpose: %v", err)
	}
	if _, err := srv.MobileExpose(t.Context(), 7449, otherTarget); !errors.Is(err, ErrPortInUse) {
		t.Fatalf("different target = %v, want ErrPortInUse", err)
	}
	if _, err := srv.Expose(t.Context(), Exposure{Port: 7449, Target: "tcp:" + echo, Admission: "allow"}); !errors.Is(err, ErrPortInUse) {
		t.Fatalf("Expose on mobile port = %v, want ErrPortInUse", err)
	}

	addrText := readAddress(t, filepath.Join(dir, "server.addr"))
	derivedPriv := derivedClientPrivateForTest(t, mobileMat, serverMat)
	mobileClient := &tailcat.Client{Key: derivedPriv, Server: tailcat.Addr(addrText), Logf: func(string, ...any) {}}
	defer mobileClient.Close()
	stream := openMobileStream(t, mobileClient, derivedPriv.Public().String())
	defer stream.Close()

	info, err := parseClientAddress(addrText)
	if err != nil {
		t.Fatal(err)
	}
	info.PresharedKey[0] ^= 0xff
	wrongClient := &tailcat.Client{Key: key.NewNode(), Server: info.Addr(), Logf: func(string, ...any) {}}
	defer wrongClient.Close()
	wCtx, wCancel := context.WithTimeout(context.Background(), 2*time.Second)
	wConn, wErr := wrongClient.DialTCPPort(wCtx, 7449)
	wCancel()
	if wErr == nil {
		_ = wConn.Close()
		t.Fatal("wrong PSK client unexpectedly connected")
	}

	if err := srv.MobileUnexpose(7449); err != nil {
		t.Fatalf("MobileUnexpose(7449): %v", err)
	}
	mobilefixture.RequireClosed(t, stream)
	if _, err := srv.MobileExpose(t.Context(), 7449, target); err != nil {
		t.Fatalf("re-expose after withdrawal: %v", err)
	}
	second := openMobileStream(t, mobileClient, derivedPriv.Public().String())
	defer second.Close()
	srv.Down()
	mobilefixture.RequireClosed(t, second)
}

func openMobileStream(t *testing.T, client *tailcat.Client, peer string) net.Conn {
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

func tryMobileExposureChild(t *testing.T) {
	t.Helper()
	target, otherTarget, result := mobilefixture.StreamTargets(t, proxyV2Signature)
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 50*time.Second)
	defer cancel()
	child := exec.CommandContext(ctx, exe, "-test.run=^TestMobileExposeWithMembershipDeliversProxyV2AndEnforcesGuards$")
	child.Env = append(os.Environ(), "TEST_TAILCAT_MOBILE_TARGET="+target, "TEST_TAILCAT_MOBILE_OTHER_TARGET="+otherTarget)
	if output, err := child.CombinedOutput(); err != nil {
		t.Fatalf("Tailcat child failed: %v\n%s", err, output)
	}
	select {
	case err := <-result:
		if err != nil {
			t.Fatal(err)
		}
	case <-ctx.Done():
		t.Fatal("parent did not receive both forwarded streams")
	}
}

type cancelBeforeHeader struct {
	net.Conn
	cancel context.CancelFunc
	wrote  bool
}

func (c *cancelBeforeHeader) SetWriteDeadline(time.Time) error {
	c.cancel()
	return nil
}

func (c *cancelBeforeHeader) Write(data []byte) (int, error) {
	c.wrote = true
	return 0, io.ErrClosedPipe
}

func TestMobileCanceledBeforeFirstWrite(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	local, peer := net.Pipe()
	defer peer.Close()
	remote, client := net.Pipe()
	defer client.Close()
	probe := &cancelBeforeHeader{Conn: local, cancel: cancel}
	exposure := &mobileExposure{exposure: MobileExposure{Port: 7449}, streams: make(map[net.Conn]*connPair)}
	engine := &Engine{up: true, mobileExposed: map[int]*mobileExposure{7449: exposure}}
	engine.forwardMobileExposure(ctx, exposure, &mobilefixture.Remote{Conn: remote}, key.NewNode().Public(), func(context.Context, string) (net.Conn, error) {
		return probe, nil
	})
	if ctx.Err() == nil || probe.wrote {
		t.Fatal("cancellation at deadline setup must prevent the first header write")
	}
}

func TestMobileUnexposeCancelsDialAndHeader(t *testing.T) {
	for _, phase := range []string{"dial", "header"} {
		t.Run(phase, func(t *testing.T) {
			ctx, cancel := context.WithCancel(t.Context())
			defer cancel()
			local, localProbe := net.Pipe()
			defer local.Close()
			defer localProbe.Close()
			remote, remoteProbe := net.Pipe()
			defer remote.Close()
			defer remoteProbe.Close()
			source := &mobilefixture.Remote{Conn: remote}
			listener := newScriptedServiceListener(0)
			exposure := &mobileExposure{
				exposure: MobileExposure{Port: 7449}, listener: listener, cancel: cancel,
				done: make(chan struct{}), streams: map[net.Conn]*connPair{source: nil},
			}
			engine := &Engine{up: true, mobileExposed: map[int]*mobileExposure{7449: exposure}}
			started := make(chan struct{})
			dial := func(ctx context.Context, _ string) (net.Conn, error) {
				if phase == "dial" {
					close(started)
					<-ctx.Done()
					return local, nil
				}
				return &mobilefixture.BlockedHeader{Conn: local, Started: started}, nil
			}
			go func() {
				defer close(exposure.done)
				engine.forwardMobileExposure(ctx, exposure, source, key.NewNode().Public(), dial)
			}()
			select {
			case <-started:
			case <-time.After(2 * time.Second):
				t.Fatalf("%s did not start", phase)
			}
			closed := make(chan error, 1)
			go func() { closed <- engine.MobileUnexpose(7449) }()
			select {
			case err := <-closed:
				if err != nil {
					t.Fatal(err)
				}
			case <-time.After(2 * time.Second):
				t.Fatalf("mobile unexpose did not cancel %s promptly", phase)
			}
			mobilefixture.RequireClosed(t, remoteProbe)
			mobilefixture.RequireClosed(t, localProbe)
		})
	}
}

type deviceIDSampleFile struct {
	MaxLength int              `json:"maxLength"`
	Pattern   string           `json:"pattern"`
	Samples   []deviceIDSample `json:"samples"`
}

type deviceIDSample struct {
	ID    string `json:"id"`
	Valid bool   `json:"valid"`
	Label string `json:"label"`
}

func TestDownClosesIdleOrdinaryConnections(t *testing.T) {
	const connectionCount = 128
	relay := labrelay.Start(t)
	dir := t.TempDir()
	keyA, materialA := writeKeyFile(t, dir, "idle-a.key")
	_, materialB := writeKeyFile(t, dir, "idle-b.key")
	server := &Engine{}
	if _, _, err := server.Up(context.Background(), upConfig(
		keyA, filepath.Join(dir, "idle-a.addr"), relay,
		[]string{derivedClientPublic(t, materialB, materialA)}, false, "",
	)); err != nil {
		t.Fatal(err)
	}
	defer server.Down()
	const port = 18447
	if _, err := server.Expose(t.Context(), Exposure{
		Port: port, Target: "tcp:" + echoServer(t),
	}); err != nil {
		t.Fatal(err)
	}
	client := &tailcat.Client{
		Key:    derivedClientPrivateForTest(t, materialB, materialA),
		Server: tailcat.Addr(readAddress(t, filepath.Join(dir, "idle-a.addr"))),
		Logf:   func(string, ...any) {},
	}
	defer client.Close()
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
	defer cancel()
	connections := make([]net.Conn, 0, connectionCount)
	for index := range connectionCount {
		conn, err := client.DialTCPPort(ctx, port)
		if err != nil {
			t.Fatalf("dial connection %d: %v", index, err)
		}
		defer conn.Close()
		if err := echoOnce(conn, "ready", 3*time.Second); err != nil {
			t.Fatalf("establish connection %d: %v", index, err)
		}
		connections = append(connections, conn)
	}

	deadline := time.Now().Add(3 * time.Second)
	for _, conn := range connections {
		if err := conn.SetReadDeadline(deadline); err != nil {
			t.Fatal(err)
		}
	}
	server.Down()
	for index, conn := range connections {
		var one [1]byte
		if n, err := conn.Read(one[:]); n != 0 || !errors.Is(err, io.EOF) {
			t.Fatalf("connection %d did not reach EOF within 3s of Down: n=%d err=%v", index, n, err)
		}
	}
}

func TestDownSharesDrainDeadline(t *testing.T) {
	const port = 7447
	const drainLimit = 3 * time.Second
	inboundRelay := labrelay.Start(t)
	outboundRelay := labrelay.Start(t)
	dir := t.TempDir()
	engineKey, engineMaterial := writeKeyFile(t, dir, "engine.key")
	_, inboundMaterial := writeKeyFile(t, dir, "inbound.key")
	inboundKey := derivedClientPrivateForTest(t, inboundMaterial, engineMaterial)
	addressFile := filepath.Join(dir, "engine.addr")
	target := "tcp:" + echoServer(t)
	eng := &Engine{}
	if _, _, err := eng.Up(t.Context(), upConfig(
		engineKey, addressFile, inboundRelay, []string{inboundKey.Public().String()}, false, target,
	)); err != nil {
		t.Fatal(err)
	}
	defer eng.Down()

	inboundClient := &tailcat.Client{
		Key: inboundKey, Server: tailcat.Addr(readAddress(t, addressFile)),
		Logf: func(string, ...any) {},
	}
	defer inboundClient.Close()
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
	defer cancel()
	inbound, err := inboundClient.DialTCPPort(ctx, port)
	if err != nil {
		t.Fatal(err)
	}
	defer inbound.Close()
	if err := echoOnce(inbound, "inbound", 5*time.Second); err != nil {
		t.Fatalf("establish inbound stream: %v", err)
	}

	var peers []*Engine
	defer func() {
		var cleanup sync.WaitGroup
		for _, peer := range peers {
			cleanup.Go(peer.Down)
		}
		cleanup.Wait()
	}()
	for i := range 4 {
		name := fmt.Sprintf("peer-%d", i)
		peerKey, peerMaterial := writeKeyFile(t, dir, name+".key")
		peerAddress := filepath.Join(dir, name+".addr")
		peer := &Engine{}
		if _, _, err := peer.Up(t.Context(), upConfig(
			peerKey, peerAddress, outboundRelay,
			[]string{derivedClientPublic(t, engineMaterial, peerMaterial)}, false, target,
		)); err != nil {
			t.Fatal(err)
		}
		peers = append(peers, peer)
		address := readAddress(t, peerAddress)
		var localPort int
		if i < 2 {
			_, localPort = growPeerSlot(t, eng, name, address, port)
		} else {
			service, err := eng.MapService(ServiceRequest{
				Name: name, DeviceID: name, Address: address,
				ServerPublic: peerMaterial.ServerPublic().String(), RemotePort: port,
				RecordGeneration: 1,
			})
			if err != nil {
				t.Fatal(err)
			}
			localPort = service.LocalPort
		}
		conn, err := net.DialTimeout("tcp", net.JoinHostPort("127.0.0.1", itoa(localPort)), 5*time.Second)
		if err != nil {
			t.Fatal(err)
		}
		defer conn.Close()
		if err := echoOnce(conn, name, 5*time.Second); err != nil {
			t.Fatalf("establish outbound stream %d: %v", i, err)
		}
	}

	outboundRelay.Close()
	if err := inbound.SetReadDeadline(time.Now().Add(drainLimit)); err != nil {
		t.Fatal(err)
	}
	started := time.Now()
	eng.Down()
	elapsed := time.Since(started)
	t.Logf("Down duration: %v", elapsed)
	if elapsed >= drainLimit {
		t.Fatalf("Down took %v, want under %v", elapsed, drainLimit)
	}
	var one [1]byte
	if n, err := inbound.Read(one[:]); n != 0 || !errors.Is(err, io.EOF) {
		t.Fatalf("reachable inbound peer did not receive EOF: n=%d err=%v", n, err)
	}
}

func TestValidateServiceRequestDeviceIDCrossLanguageSamples(t *testing.T) {
	path := filepath.Join("..", "..", "..", "..", "contract", "service-connect", "device-id-samples.json")
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("read shared device-id samples %s: %v", path, err)
	}
	var file deviceIDSampleFile
	if err := json.Unmarshal(data, &file); err != nil {
		t.Fatalf("unmarshal shared device-id samples: %v", err)
	}
	if len(file.Samples) == 0 {
		t.Fatal("shared device-id samples file has no samples")
	}

	serverKey := key.NewNode()
	info := tailcat.ConnInfo{ServerPublic: tailcat.NodePublic{NodePublic: serverKey.Public()}, RegionID: 1}
	address := string(info.Addr())
	serverPublic := serverKey.Public().String()

	for _, sample := range file.Samples {
		req := ServiceRequest{
			Name:             "api",
			DeviceID:         sample.ID,
			Address:          address,
			ServerPublic:     serverPublic,
			RemotePort:       8080,
			RecordGeneration: 1,
			LocalPort:        0,
		}
		err := validateServiceRequest(req)
		if sample.Valid && err != nil {
			t.Errorf("validateServiceRequest rejected valid deviceId %s (%q): %v", sample.Label, sample.ID, err)
		}
		if !sample.Valid && !errors.Is(err, ErrBadInput) {
			t.Errorf("validateServiceRequest accepted invalid deviceId %s (%q): %v", sample.Label, sample.ID, err)
		}
	}

	for _, badName := range []string{"svc.dot", "API", "svc:colon", ".svc", ""} {
		req := ServiceRequest{
			Name:             badName,
			DeviceID:         "d.0123456789abcdef0123456789abcdef",
			Address:          address,
			ServerPublic:     serverPublic,
			RemotePort:       8080,
			RecordGeneration: 1,
			LocalPort:        0,
		}
		if err := validateServiceRequest(req); !errors.Is(err, ErrBadInput) {
			t.Errorf("validateServiceRequest accepted invalid service name %q: %v", badName, err)
		}
	}
}

func derivedClientPrivateForTest(t *testing.T, client, server keys.Material) key.NodePrivate {
	t.Helper()
	derived, err := keys.DeriveClientPrivate(client.ClientPrivate, server.ServerPublic())
	if err != nil {
		t.Fatal(err)
	}
	return derived
}

type exposureDialFunc func(context.Context, string, string) (net.Conn, error)

func (f exposureDialFunc) DialContext(ctx context.Context, network, address string) (net.Conn, error) {
	return f(ctx, network, address)
}

func TestExposureStopsPendingDialAndProxyHeader(t *testing.T) {
	for _, phase := range []string{"revoke", "regrant", "expire", "shorten", "header"} {
		t.Run(phase, func(t *testing.T) {
			remote, client := net.Pipe()
			local, backend := net.Pipe()
			defer client.Close()
			defer backend.Close()
			peer := key.NewNode().Public()
			config := Exposure{Port: 8447, Target: "tcp:127.0.0.1:5555", Admission: "keys", ProxyProtocol: "v2"}
			port := &exposedPort{exposure: config, pairs: make(map[*connPair]struct{})}
			server := &Engine{up: true, exposed: map[int]*exposedPort{8447: port}}
			server.allowAny.Store(true)
			update := func(keys []string, deadline ...int64) {
				config.Keys, config.KeyExpiresAtMs = keys, deadline
				if _, err := server.Expose(t.Context(), config); err != nil {
					t.Fatal(err)
				}
			}
			keys := []string{peer.String()}
			if phase == "expire" {
				update(keys, time.Now().Add(time.Second).UnixMilli())
			} else {
				update(keys)
			}
			started := make(chan struct{})
			release := make(chan struct{})
			done := make(chan struct{})
			dial := func(ctx context.Context, _, _ string) (net.Conn, error) {
				if phase == "header" {
					return &mobilefixture.BlockedHeader{Conn: local, Started: started}, nil
				}
				close(started)
				<-ctx.Done()
				<-release
				return local, nil
			}
			go func() {
				defer close(done)
				server.forwardExposure(t.Context(), port, &mobilefixture.Remote{Conn: remote}, peer, true, exposureDialFunc(dial))
			}()
			select {
			case <-started:
			case <-time.After(3 * time.Second):
				t.Fatalf("%s never started", phase)
			}
			if phase == "shorten" {
				update(keys, time.Now().Add(100*time.Millisecond).UnixMilli())
			} else if phase != "expire" {
				update(nil)
				if phase == "regrant" {
					update(keys)
				}
			}
			close(release)
			mobilefixture.RequireClosed(t, client)
			mobilefixture.RequireClosed(t, backend)
			<-done
		})
	}
}
