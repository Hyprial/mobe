package serve

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/engine"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/exposuregate"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/labrelay"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/mobilefixture"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/proto"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/relay"
	"github.com/tailscale/tailcat"
)

type session struct {
	cmdW   *io.PipeWriter
	events chan proto.Event
	raw    chan string
	diag   *bytes.Buffer
	done   chan error
}

func startSession(t *testing.T) *session {
	t.Helper()
	cmdR, cmdW := io.Pipe()
	eventR, eventW := io.Pipe()
	s := &session{cmdW: cmdW, events: make(chan proto.Event, 128), raw: make(chan string, 128), diag: &bytes.Buffer{}, done: make(chan error, 1)}
	go func() { s.done <- Run(context.Background(), cmdR, eventW, s.diag); eventW.Close() }()
	go func() {
		defer close(s.events)
		scanner := bufio.NewScanner(eventR)
		scanner.Buffer(make([]byte, 4096), 2*1024*1024)
		for scanner.Scan() {
			line := scanner.Text()
			s.raw <- line
			e, err := proto.ParseEvent([]byte(line))
			if err != nil {
				t.Errorf("unparseable event: %v", err)
				continue
			}
			s.events <- e
		}
	}()
	t.Cleanup(func() { cmdW.Close(); eventR.Close() })
	return s
}
func (s *session) send(t *testing.T, line string) {
	t.Helper()
	if _, err := io.WriteString(s.cmdW, line+"\n"); err != nil {
		t.Fatal(err)
	}
}
func (s *session) expect(t *testing.T, name string) proto.Event {
	t.Helper()
	select {
	case e := <-s.events:
		if e.Event != name {
			t.Fatalf("event %s want %s: code %s", e.Event, name, e.Code)
		}
		return e
	case <-time.After(45 * time.Second):
		t.Fatal("event timeout")
	}
	return proto.Event{}
}
func (s *session) expectError(t *testing.T, code string) {
	t.Helper()
	if e := s.expect(t, "error"); e.Code != code {
		t.Fatalf("code %s want %s", e.Code, code)
	}
}
func (s *session) finish(t *testing.T) {
	t.Helper()
	s.expect(t, "exited")
	select {
	case err := <-s.done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("shutdown timeout")
	}
}
func vFrame(fields string) string {
	return `{"v":` + strconv.Itoa(proto.Version) + `,` + fields + `}`
}
func upFields(dir, keyFile string) map[string]any {
	_ = os.Chmod(dir, 0700)
	return map[string]any{"v": proto.Version, "op": "up", "requestId": "up", "keyFile": keyFile, "addressFile": filepath.Join(dir, "dev.addr"), "membershipStore": filepath.Join(dir, "tailnet", "membership.json"), "owner": "alice", "deviceId": "device", "inboundTarget": "unix:" + filepath.Join(dir, "zenoh.sock")}
}
func sendMap(t *testing.T, s *session, p map[string]any) {
	t.Helper()
	b, _ := json.Marshal(p)
	s.send(t, string(b))
}
func TestLifecycle(t *testing.T) {
	relay := labrelay.Start(t)
	dir := t.TempDir()
	keyFile := filepath.Join(dir, "dev.key")
	if _, err := keys.Generate(keyFile, false); err != nil {
		t.Fatal(err)
	}
	s := startSession(t)
	hello := s.expect(t, "hello")
	if hello.Sidecar == "" || hello.Tailcat == "" {
		t.Fatal("missing build information in hello")
	}
	want := []string{
		"map-peer", "unmap-peer", "expose", "unexpose", "peer-key",
		"tailnet-membership-v1", "tailnet-control-v2", "unix-inbound-v1",
		"service-connect-v1", "forwarding-request-id-v1", "peer-slots-v1",
		"connection-telemetry-v1", "derp-map-v1", "client-key-derivation-v1",
		"mobile-expose-v1", "mobile-local-v1", "invite-preview-v1",
		"member-signing-key-v1", "org-read-local-v1", "signed-roster-v1", "relay-v1",
	}
	got := slices.Clone(hello.Capabilities)
	slices.Sort(got)
	slices.Sort(want)
	if !slices.Equal(got, want) {
		t.Fatalf("unexpected hello capabilities: got %v, want %v", got, want)
	}
	derp := relay.Config()
	up := upFields(dir, keyFile)
	up["derp"] = map[string]any{"host": derp.Host, "derpPort": derp.DERPPort, "stunPort": derp.STUNPort, "insecureForTests": true}
	sendMap(t, s, up)
	s.expect(t, "state")
	running := s.expect(t, "state")
	if running.State != "Running" || running.RequestID != "up" || running.Readiness == nil || !running.Readiness.Sidecar || !running.Readiness.Control || running.Readiness.Member {
		t.Fatal("incorrect staged readiness")
	}
	if _, err := os.Stat(filepath.Join(dir, "zenoh.sock")); !os.IsNotExist(err) {
		t.Fatal("startup required/created Zenoh backend")
	}
	if !strings.HasPrefix(running.ServerPublic, "nodekey:") || !strings.HasPrefix(running.ClientPublic, "nodekey:") || running.Peers == nil || len(*running.Peers) != 0 || running.DERPMapSource != "override" {
		t.Fatal("bad running projection")
	}
	sendMap(t, s, map[string]any{"v": proto.Version, "op": "derive-client-key", "requestId": "derive-1", "serverPublic": running.ServerPublic})
	derived := s.expect(t, "client-key-derived")
	if derived.RequestID != "derive-1" || derived.ServerPublic != running.ServerPublic || derived.ClientPublic == running.ClientPublic {
		t.Fatal("bad derived key")
	}
	s.send(t, vFrame(`"op":"status"`))
	if status := s.expect(t, "state"); status.State != "Running" || status.ConnectionTelemetry == nil {
		t.Fatal("bad status")
	}
	s.send(t, vFrame(`"op":"membership-status","requestId":"members","params":{}`))
	if e := s.expect(t, "membership-result"); e.RequestID != "members" {
		t.Fatal("lost correlation")
	}
	s.send(t, vFrame(`"op":"down"`))
	s.finish(t)
	address, err := os.ReadFile(filepath.Join(dir, "dev.addr"))
	if err != nil {
		t.Fatal(err)
	}
	info, _ := os.Stat(filepath.Join(dir, "dev.addr"))
	if info.Mode().Perm() != 0600 {
		t.Fatal("address not private")
	}
	secrets := []string{"privkey:", "psk:", strings.TrimSpace(string(address))}
	for _, secret := range secrets {
		if strings.Contains(s.diag.String(), secret) {
			t.Fatal("diagnostic leak")
		}
	}
	for {
		select {
		case raw := <-s.raw:
			for _, secret := range secrets {
				if strings.Contains(raw, secret) {
					t.Fatal("event leak")
				}
			}
		default:
			return
		}
	}
}

func TestForwardUsesOnlyProbedRelay(t *testing.T) {
	node := labrelay.Start(t).Config()
	address := fmt.Sprintf("%s:%d", node.Host, node.DERPPort)
	var out bytes.Buffer
	input := strings.NewReader(fmt.Sprintf(`{"address":%q}`, address))
	if rc := relay.Run(t.Context(), input, &out); rc != 0 {
		t.Fatalf("local relay probe exited %d", rc)
	}
	var result struct {
		OK    bool         `json:"ok"`
		Relay relay.Config `json:"relay"`
	}
	if json.Unmarshal(out.Bytes(), &result) != nil || !result.OK || result.Relay.Address != address || len(result.Relay.CertSHA256) != 64 {
		t.Fatal("missing local relay pin")
	}
	dir := t.TempDir()
	keyFile := filepath.Join(dir, "dev.key")
	up := upFields(dir, keyFile)
	if _, err := keys.Generate(keyFile, false); err != nil {
		t.Fatal(err)
	}
	s := startSession(t)
	if !slices.Contains(s.expect(t, "hello").Capabilities, "relay-v1") {
		t.Fatal("missing relay-v1")
	}
	up["relay"] = result.Relay
	up["slots"] = []string{"tcp:127.0.0.1:0"}
	up["derpMapURL"] = "https://map.example.com/"
	sendMap(t, s, up)
	if e := s.expect(t, "error"); e.Code != proto.CodeBadRequest || e.RequestID != "up" {
		t.Fatal("conflicting relay sources must fail before startup")
	}
	delete(up, "derpMapURL")
	sendMap(t, s, up)
	if s.expect(t, "state").State != "Starting" {
		t.Fatal("missing Starting state")
	}
	running := s.expect(t, "state")
	s.send(t, vFrame(`"op":"status"`))
	status := s.expect(t, "state")
	if running.RequestID != "up" || !slices.Equal(running.Slots, status.Slots) {
		t.Fatal("lost request ID or slot binding")
	}
	for _, e := range []proto.Event{running, status} {
		if e.State != "Running" || e.DERPMapSource != "relay" || e.DERPMapURL != "" || len(e.Slots) != 1 || e.Peers == nil || len(*e.Peers) != 0 {
			t.Fatal("unexpected custom relay projection")
		}
	}
	s.send(t, vFrame(`"op":"down"`))
	s.finish(t)
	raw, err := os.ReadFile(filepath.Join(dir, "dev.addr"))
	if err != nil {
		t.Fatal(err)
	}
	info, err := tailcat.ParseAddr(tailcat.Addr(strings.TrimSpace(string(raw))))
	if err != nil || info.RegionID != 0 || len(info.Region) != 1 || len(info.Region[0].Nodes) != 1 {
		t.Fatal("address must embed exactly one relay")
	}
	peer := info.Region[0].Nodes[0]
	if peer.HostName != node.Host || peer.DERPPort != node.DERPPort || peer.CertName != "sha256-raw:"+result.Relay.CertSHA256 || peer.InsecureForTests {
		t.Fatal("address did not preserve the probed relay and certificate")
	}
	for _, value := range []string{address, result.Relay.CertSHA256, strings.TrimSpace(string(raw))} {
		if strings.Contains(s.diag.String(), value) {
			t.Fatal("private relay data in diagnostics")
		}
	}
	for len(s.raw) > 0 {
		line := <-s.raw
		if strings.Contains(line, address) || strings.Contains(line, result.Relay.CertSHA256) || strings.Contains(line, strings.TrimSpace(string(raw))) {
			t.Fatal("private relay data in event")
		}
	}
}

func TestOrgReadResultLimit(t *testing.T) {
	e := proto.Event{V: proto.Version, Event: "membership-result", Op: "org-roster-evidence", RequestID: "<&>"}
	encode := func(n int) []byte {
		e.Data = json.RawMessage(`{"members":["` + strings.Repeat("x", n) + `"]}`)
		var buf bytes.Buffer
		if err := proto.NewWriter(&buf).Write(e); err != nil {
			t.Fatal(err)
		}
		return buf.Bytes()
	}
	n := maxRequestLine - len(encode(0))
	if len(encode(n)) != maxRequestLine || boundedOrgResult(e).Event != "membership-result" {
		t.Fatal("rejected exact result limit")
	}
	if len(encode(n+1)) != maxRequestLine+1 {
		t.Fatal("bad fixture")
	}
	got := boundedOrgResult(e)
	if got.Event != "error" || got.Code != "MEMBERSHIP_LIMIT_EXCEEDED" || got.RequestID != e.RequestID || got.Op != e.Op || got.Data != nil {
		t.Fatal("oversized response must preserve correlation only")
	}
}

func TestLegacyLineLimitOpenPipe(t *testing.T) {
	s := startSession(t)
	s.expect(t, "hello")
	line := vFrame(`"op":"status","requestId":"legacy"`)
	line += strings.Repeat(" ", maxRequestLine-1-len(line))
	s.send(t, line)
	if s.expect(t, "state").RequestID != "legacy" {
		t.Fatal("lost exact-limit status")
	}
	if _, err := io.WriteString(s.cmdW, line+" "); err != nil {
		t.Fatal(err)
	}
	select {
	case e := <-s.events:
		if e.Event != "error" || e.Code != proto.CodeBadRequest {
			t.Fatal("legacy full pipe", e.Event, e.Code)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("full legacy line waited for another byte or EOF")
	}
	s.finish(t)
}

func TestLegacyLineLimit(t *testing.T) {
	line := vFrame(`"op":"status","requestId":"org-roster-evidence"`)
	line += strings.Repeat(" ", maxRequestLine-len(line))
	input := strings.NewReader(line + "\n" + vFrame(`"op":"status"`) + "\n")
	var output bytes.Buffer
	if err := Run(context.Background(), input, &output, io.Discard); err != nil {
		t.Fatal(err)
	}
	de := json.NewDecoder(&output)
	for _, name := range []string{"hello", "error", "exited"} {
		var event proto.Event
		if de.Decode(&event) != nil || event.Event != name || (name == "error" && event.Code != proto.CodeBadRequest) {
			t.Fatal("legacy oversized command", event.Event, event.Code)
		}
	}
}

func TestOrgReadLineLimit(t *testing.T) {
	s := startSession(t)
	s.expect(t, "hello")
	line := vFrame(`"op":"org-roster-evidence","requestId":"e","params":{"tailnetId":"root","spaceId":"root"}`)
	line += strings.Repeat(" ", maxRequestLine-1-len(line))
	s.send(t, line)
	s.expectError(t, proto.CodeNotUp)
	for _, suffix := range []string{" ", "\r", strings.Repeat(" ", maxRequestLine)} {
		s.send(t, line+suffix)
		s.expectError(t, "MEMBERSHIP_LIMIT_EXCEEDED")
		s.send(t, vFrame(`"op":"status","requestId":"next"`))
		if s.expect(t, "state").RequestID != "next" {
			t.Fatal("lost next command")
		}
	}
	s.send(t, vFrame(`"op":"down"`))
	s.finish(t)
}

func TestBadRequests(t *testing.T) {
	s := startSession(t)
	s.expect(t, "hello")
	for _, line := range []string{vFrame(`"op":"unknown"`), vFrame(`"op":"status","mystery":1`), `not json`} {
		s.send(t, line)
		s.expectError(t, proto.CodeBadRequest)
	}
	for _, line := range []string{`{"v":2,"op":"status"}`, `{"v":3,"op":"status"}`, `{"v":5,"op":"status"}`, `{"v":6,"op":"status"}`} {
		s.send(t, line)
		s.expectError(t, "SIDECAR_PROTOCOL_MISMATCH")
	}
	s.send(t, vFrame(`"op":"status"`))
	if s.expect(t, "state").State != "Down" {
		t.Fatal("not down")
	}
	s.cmdW.Close()
	s.finish(t)
}
func TestParseErrorEchoesOnlyValidRequestID(t *testing.T) {
	s := startSession(t)
	s.expect(t, "hello")
	for _, op := range []string{"allow", "map-service", "member-revoke"} {
		sendMap(t, s, map[string]any{"v": proto.Version, "op": op, "requestId": "bad"})
		e := s.expect(t, "error")
		if e.RequestID != "bad" || e.Code != proto.CodeBadRequest {
			t.Fatal("lost error correlation")
		}
	}
	sendMap(t, s, map[string]any{"v": proto.Version, "op": "allow", "requestId": strings.Repeat("x", 129)})
	if s.expect(t, "error").RequestID != "" {
		t.Fatal("oversized correlation echoed")
	}
	s.send(t, vFrame(`"op":"down"`))
	s.finish(t)
}
func TestNotUpErrors(t *testing.T) {
	s := startSession(t)
	s.expect(t, "hello")
	for _, line := range []string{
		vFrame(`"op":"map-peer","peer":"a","address":"tcPlaceholder","slot":"/a/s0"`),
		vFrame(`"op":"unmap-peer","peer":"a"`),
		vFrame(`"op":"expose","port":8447,"target":"tcp:127.0.0.1:80","proxyProtocol":"","admission":"allow"`),
		vFrame(`"op":"peer-key","addr":"[fd7a::1]:8447"`),
		vFrame(`"op":"membership-status","requestId":"r","params":{}`),
	} {
		s.send(t, line)
		s.expectError(t, proto.CodeNotUp)
	}
	for _, op := range []string{"unmap-service", "service-status"} {
		p := map[string]any{"v": proto.Version, "op": op, "requestId": "r"}
		if op == "unmap-service" {
			p["name"] = "api"
		}
		sendMap(t, s, p)
		if e := s.expect(t, "service-failed"); e.RequestID != "r" || e.Code != proto.CodeNotUp {
			t.Fatal("bad service error")
		}
	}
	s.send(t, vFrame(`"op":"map-peer","requestId":"map","peer":"a","address":"tcPlaceholder","slot":"/a/s0"`))
	if e := s.expect(t, "error"); e.RequestID != "map" || e.Code != proto.CodeNotUp {
		t.Fatal("bad map error")
	}
	s.send(t, vFrame(`"op":"down"`))
	s.finish(t)
}
func TestKeyFileInvalid(t *testing.T) {
	dir := t.TempDir()
	s := startSession(t)
	s.expect(t, "hello")
	sendMap(t, s, upFields(dir, filepath.Join(dir, "absent.key")))
	s.expect(t, "state")
	s.expectError(t, proto.CodeKeyFileInvalid)
	s.send(t, vFrame(`"op":"status"`))
	if s.expect(t, "state").State != "Down" {
		t.Fatal("not down")
	}
	s.send(t, vFrame(`"op":"down"`))
	s.finish(t)
}

func TestExposeKeysThroughServe(t *testing.T) {
	relay := labrelay.Start(t)
	dir := t.TempDir()
	keyFile := filepath.Join(dir, "dev.key")
	if _, err := keys.Generate(keyFile, false); err != nil {
		t.Fatal(err)
	}
	s := startSession(t)
	s.expect(t, "hello")
	derp := relay.Config()
	up := upFields(dir, keyFile)
	up["v"] = proto.Version
	up["derp"] = map[string]any{"host": derp.Host, "derpPort": derp.DERPPort, "stunPort": derp.STUNPort, "insecureForTests": true}
	sendMap(t, s, up)
	s.expect(t, "state")
	s.expect(t, "state")

	keyA := "nodekey:0000000000000000000000000000000000000000000000000000000000000001"
	for len(s.raw) > 0 {
		<-s.raw
	}
	sendMap(t, s, map[string]any{
		"v": proto.Version, "op": "expose", "requestId": "exp-1",
		"port": 8447, "target": "tcp:127.0.0.1:8080", "proxyProtocol": "",
		"admission": "keys", "keys": []string{keyA},
	})
	exposed := s.expect(t, "exposed")
	if exposed.RequestID != "exp-1" || exposed.Admission == nil || *exposed.Admission != proto.AdmissionKeys || exposed.KeyCount == nil || *exposed.KeyCount != 1 {
		t.Fatalf("unexpected exposed event: %+v", exposed)
	}
	rawExposed := <-s.raw
	if strings.Contains(rawExposed, `"keys":`) || strings.Contains(rawExposed, keyA) {
		t.Fatalf("exposed event echoed keys: %s", rawExposed)
	}

	sendMap(t, s, map[string]any{
		"v": proto.Version, "op": "expose", "requestId": "exp-2",
		"port": 8447, "target": "tcp:127.0.0.1:8080", "proxyProtocol": "",
		"admission": "keys", "keys": []string{},
	})
	replaced := s.expect(t, "exposed")
	if replaced.RequestID != "exp-2" || replaced.Admission == nil || *replaced.Admission != proto.AdmissionKeys || replaced.KeyCount == nil || *replaced.KeyCount != 0 {
		t.Fatalf("unexpected replaced exposed event: %+v", replaced)
	}
	<-s.raw

	sendMap(t, s, map[string]any{
		"v": proto.Version, "op": "expose", "requestId": "exp-allow",
		"port": 8447, "target": "tcp:127.0.0.1:8080", "proxyProtocol": "",
		"admission": "allow",
	})
	allowed := s.expect(t, "exposed")
	if allowed.RequestID != "exp-allow" || allowed.Admission == nil || *allowed.Admission != proto.AdmissionAllow || allowed.KeyCount != nil {
		t.Fatalf("unexpected allow exposed event: %+v", allowed)
	}
	rawAllowed := <-s.raw
	if strings.Contains(rawAllowed, `"keyCount"`) {
		t.Fatalf("allow exposed event echoed keyCount: %s", rawAllowed)
	}

	sendMap(t, s, map[string]any{
		"v": proto.Version, "op": "expose", "requestId": "exp-no-admission",
		"port": 8447, "target": "tcp:127.0.0.1:8080", "proxyProtocol": "",
	})
	missingAdmission := s.expect(t, "error")
	if missingAdmission.Code != proto.CodeBadRequest || missingAdmission.RequestID != "exp-no-admission" {
		t.Fatalf("missing admission error = %+v", missingAdmission)
	}

	sendMap(t, s, map[string]any{
		"v": proto.Version, "op": "expose", "requestId": "exp-bad",
		"port": 8447, "target": "tcp:127.0.0.1:8080", "proxyProtocol": "",
		"admission": "keys",
	})
	bad := s.expect(t, "error")
	if bad.Code != proto.CodeBadRequest || bad.RequestID != "exp-bad" {
		t.Fatalf("bad expose error = %+v", bad)
	}

	overCap := make([]string, exposuregate.MaxKeys+1)
	for i := range overCap {
		overCap[i] = fmt.Sprintf("nodekey:%064x", i+1)
	}
	sendMap(t, s, map[string]any{
		"v": proto.Version, "op": "expose", "requestId": "exp-over-cap",
		"port": 8447, "target": "tcp:127.0.0.1:8080", "proxyProtocol": "",
		"admission": "keys", "keys": overCap,
	})
	tooMany := s.expect(t, "error")
	if tooMany.Code != proto.CodeBadRequest || tooMany.RequestID != "exp-over-cap" {
		t.Fatalf("over-cap expose error = %+v", tooMany)
	}
	s.send(t, vFrame(`"op":"status","requestId":"still-alive"`))
	alive := s.expect(t, "state")
	if alive.RequestID != "still-alive" || alive.State != "Running" {
		t.Fatalf("sidecar did not stay alive after over-cap expose: %+v", alive)
	}

	s.send(t, vFrame(`"op":"down"`))
	s.finish(t)
}

func TestMobileExposeThroughServe(t *testing.T) {
	relay := labrelay.Start(t)
	dir := t.TempDir()
	keyFile := filepath.Join(dir, "dev.key")
	if _, err := keys.Generate(keyFile, false); err != nil {
		t.Fatal(err)
	}
	target, _ := mobilefixture.Listen(t)

	s := startSession(t)
	hello := s.expect(t, "hello")
	for _, capability := range []string{"mobile-expose-v1", "mobile-local-v1"} {
		if !slices.Contains(hello.Capabilities, capability) {
			t.Fatalf("hello capabilities missing %s: %v", capability, hello.Capabilities)
		}
	}

	derp := relay.Config()
	up := upFields(dir, keyFile)
	up["v"] = proto.Version
	up["controlPort"] = 7448
	up["peerPort"] = 7447
	up["derp"] = map[string]any{"host": derp.Host, "derpPort": derp.DERPPort, "stunPort": derp.STUNPort, "insecureForTests": true}
	sendMap(t, s, up)
	s.expect(t, "state")
	s.expect(t, "state")

	sendMap(t, s, map[string]any{
		"v": proto.Version, "op": "mobile-expose", "requestId": "mob-tcp",
		"port": 7449, "target": "tcp:127.0.0.1:8080",
	})
	badTCP := s.expect(t, "error")
	if badTCP.Code != proto.CodeBadRequest || badTCP.RequestID != "mob-tcp" {
		t.Fatalf("tcp mobile-expose error = %+v", badTCP)
	}

	sendMap(t, s, map[string]any{
		"v": proto.Version, "op": "mobile-expose", "requestId": "mob-7448",
		"port": 7448, "target": target,
	})
	conflict := s.expect(t, "error")
	if conflict.Code != proto.CodePortInUse || conflict.RequestID != "mob-7448" {
		t.Fatalf("controlPort conflict error = %+v", conflict)
	}

	sendMap(t, s, map[string]any{
		"v": proto.Version, "op": "mobile-expose", "requestId": "mob-1",
		"port": 7449, "target": target,
	})
	exposed := s.expect(t, "mobile-exposed")
	if exposed.RequestID != "mob-1" || exposed.Port != 7449 || exposed.Target != target ||
		exposed.ProxyProtocol == nil || *exposed.ProxyProtocol != "v2" {
		t.Fatalf("unexpected mobile-exposed event: %+v", exposed)
	}

	sendMap(t, s, map[string]any{
		"v": proto.Version, "op": "mobile-unexpose", "requestId": "mob-2",
		"port": 7449,
	})
	unexposed := s.expect(t, "mobile-unexposed")
	if unexposed.RequestID != "mob-2" || unexposed.Port != 7449 {
		t.Fatalf("unexpected mobile-unexposed event: %+v", unexposed)
	}

	s.send(t, vFrame(`"op":"down"`))
	s.finish(t)
}

func TestARelayListFailureNamesOnlyTheHost(t *testing.T) {
	keyFile := filepath.Join(t.TempDir(), "key")
	if _, err := keys.Generate(keyFile, false); err != nil {
		t.Fatal(err)
	}
	_, _, err := (&engine.Engine{}).Up(t.Context(), engine.UpConfig{
		KeyFile: keyFile, PeerPort: 7447, AddressFile: filepath.Join(t.TempDir(), "address"), DERPMapCacheDir: t.TempDir(),
		DERPMapURL: "http://someone:secret@127.0.0.1:1/private/map.json?token=secret",
	})
	var line bytes.Buffer
	if err := writeError(proto.NewWriter(&line), err, proto.CodeStartFailed, "up"); err != nil {
		t.Fatal(err)
	}
	var event proto.Event
	if err := json.Unmarshal(line.Bytes(), &event); err != nil {
		t.Fatal(err)
	}
	if event.Code != proto.CodeRelayMapUnreachable || event.RelayMapHost != "127.0.0.1" {
		t.Fatalf("code %s, host %q", event.Code, event.RelayMapHost)
	}
	for _, private := range []string{"someone", "secret", "private", "http://"} {
		if strings.Contains(line.String(), private) {
			t.Errorf("the event shows %q: %s", private, line.String())
		}
	}
}

func TestAMissingNetworkHasItsOwnCode(t *testing.T) {
	for cause, want := range map[error]string{
		engine.ErrRelayMapUnreachable: "RELAY_MAP_UNREACHABLE",
		engine.ErrRelayMapUntrusted:   "RELAY_MAP_UNTRUSTED",
	} {
		err := fmt.Errorf("%w: %w", cause, context.DeadlineExceeded)
		if got := codeFor(err, proto.CodeStartFailed); got != want {
			t.Fatalf("code %s, want %s", got, want)
		}
	}
}
