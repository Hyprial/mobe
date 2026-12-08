// Handle lifecycle regression tests use in-memory connections for deterministic
// concurrency boundaries; the locked Tailcat implementation is covered by the
// separate real relay-loss integration test, not replaced by these fakes.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"
)

type fakeTransport struct {
	mu           sync.Mutex
	connections  []net.Conn
	peers        chan net.Conn
	closeStarted chan struct{}
	closeBlock   chan struct{}
	closeOnce    sync.Once
	readEntered  chan struct{}
	writeEntered chan struct{}
	readOnce     sync.Once
	writeOnce    sync.Once
}

func newFakeTransport() *fakeTransport {
	return &fakeTransport{
		peers: make(chan net.Conn, 4), closeStarted: make(chan struct{}),
		readEntered: make(chan struct{}), writeEntered: make(chan struct{}),
	}
}

type signaledConn struct {
	net.Conn
	owner *fakeTransport
}

func (c *signaledConn) Read(buffer []byte) (int, error) {
	c.owner.readOnce.Do(func() { close(c.owner.readEntered) })
	return c.Conn.Read(buffer)
}

func (c *signaledConn) Write(buffer []byte) (int, error) {
	c.owner.writeOnce.Do(func() { close(c.owner.writeEntered) })
	return c.Conn.Write(buffer)
}

func (f *fakeTransport) Dial(context.Context, uint16) (net.Conn, error) {
	client, peer := net.Pipe()
	connection := &signaledConn{Conn: client, owner: f}
	f.mu.Lock()
	f.connections = append(f.connections, connection)
	f.mu.Unlock()
	f.peers <- peer
	return connection, nil
}

func (f *fakeTransport) Close() error {
	f.closeOnce.Do(func() {
		f.mu.Lock()
		for _, connection := range f.connections {
			_ = connection.Close()
		}
		f.mu.Unlock()
		close(f.closeStarted)
		if f.closeBlock != nil {
			<-f.closeBlock
		}
	})
	return nil
}

type nativeWakeTransport struct {
	wake        chan struct{}
	closeOnce   sync.Once
	readOnce    sync.Once
	readEntered chan struct{}
	peer        net.Conn
}

type nativeWakeConn struct {
	net.Conn
	owner *nativeWakeTransport
}

func (c *nativeWakeConn) Read([]byte) (int, error) {
	c.owner.readOnce.Do(func() { close(c.owner.readEntered) })
	<-c.owner.wake
	return 0, net.ErrClosed
}

func (c *nativeWakeConn) Close() error { return nil }

func (t *nativeWakeTransport) Dial(context.Context, uint16) (net.Conn, error) {
	client, peer := net.Pipe()
	t.peer = peer
	return &nativeWakeConn{Conn: client, owner: t}, nil
}

func (t *nativeWakeTransport) Close() error {
	t.closeOnce.Do(func() { close(t.wake) })
	return nil
}

func fakeConfig() Config {
	return Config{Address: "address", ClientPrivate: "private", ExpectedServerPublic: "server", Timeout: time.Second}
}

func TestRegistryOpenPublishesOnlyInitializedClient(t *testing.T) {
	entered := make(chan struct{})
	release := make(chan struct{})
	type openResult struct {
		id     uint64
		public string
		code   Code
	}
	opened := make(chan openResult, 1)
	registry := newRegistry(func(Config) (clientTransport, string, Code) {
		close(entered)
		<-release
		return newFakeTransport(), "verified-server", CodeOK
	})
	go func() {
		id, public, code := registry.OpenClient(fakeConfig())
		opened <- openResult{id: id, public: public, code: code}
	}()
	<-entered
	if _, code := registry.Dial(clientKind|4, 80, time.Second); code != CodeInvalidHandle {
		t.Fatalf("dial during open code=%v", code)
	}
	if code := registry.CloseClient(clientKind | 4); code != CodeInvalidHandle {
		t.Fatalf("close during open code=%v", code)
	}
	if _, _, code := registry.OpenClient(fakeConfig()); code != CodeBusy {
		t.Fatalf("duplicate open code=%v", code)
	}
	close(release)
	result := <-opened
	if result.code != CodeOK || result.public != "verified-server" {
		t.Fatalf("open result=%+v", result)
	}
	if public, code := registry.ServerPublic(result.id); code != CodeOK || public != "verified-server" {
		t.Fatalf("server public=%q code=%v", public, code)
	}
	if code := registry.CloseClient(result.id); code != CodeOK {
		t.Fatal(code)
	}
	if _, code := registry.ServerPublic(result.id); code != CodeClosed {
		t.Fatalf("server public after close code=%v", code)
	}
}

func TestRegistryCloseRecoveryAndHandleGeneration(t *testing.T) {
	var created []*fakeTransport
	registry := newRegistry(func(Config) (clientTransport, string, Code) {
		transport := newFakeTransport()
		if len(created) == 0 {
			transport.closeBlock = make(chan struct{})
		}
		created = append(created, transport)
		return transport, "verified-server", CodeOK
	})
	first, public, code := registry.OpenClient(fakeConfig())
	if code != CodeOK || public != "verified-server" {
		t.Fatalf("open: code=%v public=%q", code, public)
	}
	if _, _, code := registry.OpenClient(fakeConfig()); code != CodeBusy {
		t.Fatalf("duplicate open code=%v", code)
	}
	firstClosed := make(chan Code, 1)
	go func() { firstClosed <- registry.CloseClient(first) }()
	<-created[0].closeStarted
	secondClosed := make(chan Code, 1)
	go func() { secondClosed <- registry.CloseClient(first) }()
	select {
	case code := <-secondClosed:
		t.Fatalf("concurrent close returned before native teardown: %v", code)
	case <-time.After(30 * time.Millisecond):
	}
	if _, _, code := registry.OpenClient(fakeConfig()); code != CodeBusy {
		t.Fatalf("open during close code=%v", code)
	}
	close(created[0].closeBlock)
	if code := <-firstClosed; code != CodeOK {
		t.Fatal(code)
	}
	if code := <-secondClosed; code != CodeOK {
		t.Fatal(code)
	}
	if code := registry.CloseClient(first); code != CodeOK {
		t.Fatalf("idempotent close=%v", code)
	}
	second, _, code := registry.OpenClient(fakeConfig())
	if code != CodeOK || second <= first {
		t.Fatalf("reopen: id=%d first=%d code=%v", second, first, code)
	}
	if code := registry.CloseClient(second); code != CodeOK {
		t.Fatal(code)
	}
	if code := registry.CloseClient(second + 4); code != CodeInvalidHandle {
		t.Fatalf("future handle close=%v", code)
	}
	if _, code := registry.Dial(first, 1, time.Second); code != CodeClosed {
		t.Fatalf("retired client dial=%v", code)
	}
}

func TestRegistryCloseClientPreemptsReadAndRetiresStream(t *testing.T) {
	transport := newFakeTransport()
	registry := newRegistry(func(Config) (clientTransport, string, Code) {
		return transport, "verified-server", CodeOK
	})
	client, _, code := registry.OpenClient(fakeConfig())
	if code != CodeOK {
		t.Fatal(code)
	}
	stream, code := registry.Dial(client, 80, time.Second)
	if code != CodeOK {
		t.Fatal(code)
	}
	peer := <-transport.peers
	defer peer.Close()
	readResult := make(chan Code, 1)
	go func() {
		_, readCode := registry.Read(stream, make([]byte, 1), 5*time.Second)
		readResult <- readCode
	}()
	closed := make(chan Code, 1)
	go func() { closed <- registry.CloseClient(client) }()
	select {
	case code := <-closed:
		if code != CodeOK {
			t.Fatal(code)
		}
	case <-time.After(time.Second):
		t.Fatal("client close blocked behind read")
	}
	select {
	case code := <-readResult:
		if code == CodeOK || code == CodeTimeout {
			t.Fatalf("read after close code=%v", code)
		}
	case <-time.After(time.Second):
		t.Fatal("read remained blocked")
	}
	if code := registry.CloseStream(stream); code != CodeOK {
		t.Fatalf("stream close after client close=%v", code)
	}
	if _, code := registry.Read(stream, make([]byte, 1), time.Second); code != CodeClosed {
		t.Fatalf("retired stream read=%v", code)
	}
	if code := registry.CloseClient(client + 1); code != CodeInvalidHandle {
		t.Fatalf("cross-kind close=%v", code)
	}
}

func TestRegistryCloseClientNativeCloseWakesPendingRead(t *testing.T) {
	transport := &nativeWakeTransport{wake: make(chan struct{}), readEntered: make(chan struct{})}
	registry := newRegistry(func(Config) (clientTransport, string, Code) {
		return transport, "verified-server", CodeOK
	})
	client, _, code := registry.OpenClient(fakeConfig())
	if code != CodeOK {
		t.Fatal(code)
	}
	stream, code := registry.Dial(client, 80, time.Second)
	if code != CodeOK {
		t.Fatal(code)
	}
	defer transport.peer.Close()
	readResult := make(chan Code, 1)
	go func() {
		_, readCode := registry.Read(stream, make([]byte, 1), 5*time.Second)
		readResult <- readCode
	}()
	<-transport.readEntered
	closed := make(chan Code, 1)
	go func() { closed <- registry.CloseClient(client) }()
	select {
	case code := <-closed:
		if code != CodeOK {
			t.Fatal(code)
		}
	case <-time.After(time.Second):
		t.Fatal("client Close waited for pending Read before native Close")
	}
	select {
	case code := <-readResult:
		if code != CodeClosed {
			t.Fatalf("pending read code=%v", code)
		}
	case <-time.After(time.Second):
		t.Fatal("native Close did not wake pending Read")
	}
}

func TestRegistryReadWriteAndCloseWrite(t *testing.T) {
	transport := newFakeTransport()
	registry := newRegistry(func(Config) (clientTransport, string, Code) {
		return transport, "verified-server", CodeOK
	})
	client, _, _ := registry.OpenClient(fakeConfig())
	stream, code := registry.Dial(client, 80, time.Second)
	if code != CodeOK {
		t.Fatal(code)
	}
	peer := <-transport.peers
	go func() {
		_, _ = peer.Write([]byte("abc"))
	}()
	buffer := make([]byte, 3)
	count, code := registry.Read(stream, buffer, time.Second)
	if code != CodeOK || string(buffer[:count]) != "abc" {
		t.Fatalf("read count=%d code=%v data=%q", count, code, buffer)
	}
	writeResult := make(chan struct{})
	go func() {
		buffer := make([]byte, 2)
		_, _ = io.ReadFull(peer, buffer)
		close(writeResult)
	}()
	count, code = registry.Write(stream, []byte("de"), time.Second)
	if code != CodeOK || count != 2 {
		t.Fatalf("write count=%d code=%v", count, code)
	}
	<-writeResult
	if code := registry.CloseWrite(stream); code != CodeUnsupported {
		t.Fatalf("CloseWrite on pipe=%v", code)
	}
	_ = peer.Close()
	if code := registry.CloseClient(client); code != CodeOK {
		t.Fatal(code)
	}
}

func TestRegistryRejectsSameDirectionOverlapButAllowsReadWrite(t *testing.T) {
	transport := newFakeTransport()
	registry := newRegistry(func(Config) (clientTransport, string, Code) {
		return transport, "verified-server", CodeOK
	})
	client, _, _ := registry.OpenClient(fakeConfig())
	stream, code := registry.Dial(client, 80, time.Second)
	if code != CodeOK {
		t.Fatal(code)
	}
	peer := <-transport.peers
	defer peer.Close()
	readResult := make(chan Code, 1)
	go func() {
		_, readCode := registry.Read(stream, make([]byte, 1), 5*time.Second)
		readResult <- readCode
	}()
	<-transport.readEntered
	if _, code := registry.Read(stream, make([]byte, 1), time.Second); code != CodeBusy {
		t.Fatalf("overlapping read code=%v", code)
	}
	writeResult := make(chan Code, 1)
	go func() {
		_, writeCode := registry.Write(stream, []byte("w"), 5*time.Second)
		writeResult <- writeCode
	}()
	<-transport.writeEntered
	if _, code := registry.Write(stream, []byte("x"), time.Second); code != CodeBusy {
		t.Fatalf("overlapping write code=%v", code)
	}
	if code := registry.CloseClient(client); code != CodeOK {
		t.Fatal(code)
	}
	if code := <-readResult; code == CodeOK {
		t.Fatal("blocked read succeeded after close")
	}
	if code := <-writeResult; code == CodeOK {
		t.Fatal("blocked write succeeded after close")
	}
}

type blockingDialTransport struct {
	entered chan struct{}
}

func (b *blockingDialTransport) Dial(ctx context.Context, _ uint16) (net.Conn, error) {
	close(b.entered)
	<-ctx.Done()
	return nil, ctx.Err()
}

func (b *blockingDialTransport) Close() error { return nil }

func TestRegistryCloseClientCancelsDial(t *testing.T) {
	transport := &blockingDialTransport{entered: make(chan struct{})}
	registry := newRegistry(func(Config) (clientTransport, string, Code) {
		return transport, "verified-server", CodeOK
	})
	client, _, code := registry.OpenClient(fakeConfig())
	if code != CodeOK {
		t.Fatal(code)
	}
	dialResult := make(chan Code, 1)
	go func() {
		_, dialCode := registry.Dial(client, 80, 5*time.Second)
		dialResult <- dialCode
	}()
	<-transport.entered
	closed := make(chan Code, 1)
	go func() { closed <- registry.CloseClient(client) }()
	select {
	case code := <-closed:
		if code != CodeOK {
			t.Fatal(code)
		}
	case <-time.After(time.Second):
		t.Fatal("client close did not cancel dial")
	}
	if code := <-dialResult; code != CodeTransport {
		t.Fatalf("cancelled dial code=%v", code)
	}
}

func TestRegistryReopenDelayExpiresWithoutAnotherOpen(t *testing.T) {
	registry := newRegistry(func(Config) (clientTransport, string, Code) {
		return newFakeTransport(), "verified-server", CodeOK
	})
	registry.reopenDelay = 30 * time.Millisecond
	client, _, code := registry.OpenClient(fakeConfig())
	if code != CodeOK {
		t.Fatal(code)
	}
	if code := registry.CloseClient(client); code != CodeOK {
		t.Fatal(code)
	}
	registry.mu.Lock()
	_, retained := registry.reopenAfter[fakeConfig().ExpectedServerPublic]
	registry.mu.Unlock()
	if !retained {
		t.Fatal("reopen deadline was not recorded")
	}
	deadline := time.Now().Add(time.Second)
	for {
		registry.mu.Lock()
		_, retained = registry.reopenAfter[fakeConfig().ExpectedServerPublic]
		registry.mu.Unlock()
		if !retained {
			return
		}
		if time.Now().After(deadline) {
			t.Fatal("expired reopen deadline remained without another Open")
		}
		time.Sleep(5 * time.Millisecond)
	}
}

func TestRegistryReopenWaitSharesOpenTimeout(t *testing.T) {
	calls := 0
	entered := make([]time.Time, 0, 1)
	registry := newRegistry(func(Config) (clientTransport, string, Code) {
		calls++
		entered = append(entered, time.Now())
		return newFakeTransport(), "verified-server", CodeOK
	})
	registry.reopenDelay = 300 * time.Millisecond
	originalDeadline := time.Now().Add(registry.reopenDelay)
	registry.reopenAfter[fakeConfig().ExpectedServerPublic] = originalDeadline
	config := fakeConfig()
	config.Timeout = 40 * time.Millisecond
	started := time.Now()
	if _, _, code := registry.OpenClient(config); code != CodeTimeout {
		t.Fatalf("open with reopen wait code=%v calls=%d", code, calls)
	}
	if elapsed := time.Since(started); elapsed > 200*time.Millisecond {
		t.Fatalf("open exceeded total timeout: %s", elapsed)
	}
	if calls != 0 {
		t.Fatalf("native open started after total timeout: %d", calls)
	}
	registry.mu.Lock()
	_, reserved := registry.byServer[config.ExpectedServerPublic]
	retainedDeadline := registry.reopenAfter[config.ExpectedServerPublic]
	registry.mu.Unlock()
	if reserved {
		t.Fatal("timed out open retained its server reservation")
	}
	if !retainedDeadline.Equal(originalDeadline) {
		t.Fatalf("short open changed original reopen deadline: got=%v want=%v", retainedDeadline, originalDeadline)
	}
	config.Timeout = time.Second
	client, _, code := registry.OpenClient(config)
	if code != CodeOK {
		t.Fatalf("normal open after short timeout code=%v", code)
	}
	if len(entered) != 1 || entered[0].Before(originalDeadline) {
		t.Fatalf("normal open bypassed original deadline: entered=%v deadline=%v", entered, originalDeadline)
	}
	if code := registry.CloseClient(client); code != CodeOK {
		t.Fatal(code)
	}
}

func TestRegistryRejectsNeverIssuedCrossKindHandle(t *testing.T) {
	transport := newFakeTransport()
	registry := newRegistry(func(Config) (clientTransport, string, Code) {
		return transport, "verified-server", CodeOK
	})
	client, _, code := registry.OpenClient(fakeConfig())
	if code != CodeOK {
		t.Fatal(code)
	}
	unissuedStream := uint64(2)<<2 | streamKind
	assertInvalidStream := func() {
		t.Helper()
		if code := registry.CloseStream(unissuedStream); code != CodeInvalidHandle {
			t.Fatalf("never-issued stream close code=%v", code)
		}
		if _, code := registry.Read(unissuedStream, make([]byte, 1), time.Second); code != CodeInvalidHandle {
			t.Fatalf("never-issued stream read code=%v", code)
		}
	}
	assertInvalidStream()
	stream, code := registry.Dial(client, 80, time.Second)
	if code != CodeOK {
		t.Fatal(code)
	}
	if client != clientKind|4 || stream != streamKind|4 {
		t.Fatalf("first per-kind handles client=%d stream=%d", client, stream)
	}
	assertInvalidStream()
	peer := <-transport.peers
	_ = peer.Close()
	otherConfig := fakeConfig()
	otherConfig.ExpectedServerPublic = "other-server"
	otherClient, _, code := registry.OpenClient(otherConfig)
	if code != CodeOK {
		t.Fatal(code)
	}
	if otherClient != clientKind|8 {
		t.Fatalf("second client handle=%d", otherClient)
	}
	assertInvalidStream()
	if code := registry.CloseStream(stream); code != CodeOK {
		t.Fatal(code)
	}
	if _, code := registry.Read(stream, make([]byte, 1), time.Second); code != CodeClosed {
		t.Fatalf("retired stream read code=%v", code)
	}
	if code := registry.CloseStream(unissuedStream + 4); code != CodeInvalidHandle {
		t.Fatalf("future stream close code=%v", code)
	}
	if code := registry.CloseClient(client); code != CodeOK {
		t.Fatal(code)
	}
	if code := registry.CloseClient(otherClient); code != CodeOK {
		t.Fatal(code)
	}
}

//go:noinline
func holdDiagnosticMarker(marker [4]uint64, generic uint64, entered chan<- string, release <-chan struct{}, done chan<- struct{}) {
	defer close(done)
	entered <- currentGoroutineID()
	<-release
	if marker[0] == 0 || generic == 0 {
		panic("diagnostic marker was optimized away")
	}
}

func TestDiagnosticSnapshotRedactsByValueMarker(t *testing.T) {
	marker := [4]uint64{0x1111111111111111, 0x2222222222222222, 0x3333333333333333, 0x4444444444444444}
	generic := uint64(0x5eed5eed5eed5eed)
	entered := make(chan string, 1)
	release := make(chan struct{})
	done := make(chan struct{})
	go holdDiagnosticMarker(marker, generic, entered, release, done)
	id := <-entered
	defer func() {
		close(release)
		<-done
	}()
	buffer := make([]byte, 4<<20)
	count := runtime.Stack(buffer, true)
	if count == len(buffer) {
		t.Fatal("raw stack buffer is full")
	}
	raw := string(buffer[:count])
	for _, word := range []string{"0x1111111111111111", "0x2222222222222222", "0x3333333333333333", "0x4444444444444444", "0x5eed5eed5eed5eed"} {
		if !strings.Contains(raw, word) {
			t.Fatalf("unfiltered positive control lacks %s in holdDiagnosticMarker frame", word)
		}
	}
	payload, err := diagnosticSnapshot("redaction_test")
	if err != nil {
		t.Fatal(err)
	}
	var record diagnosticRecord
	if err := json.Unmarshal(payload, &record); err != nil {
		t.Fatal(err)
	}
	for _, word := range []string{"0x1111111111111111", "0x2222222222222222", "0x3333333333333333", "0x4444444444444444", "0x5eed5eed5eed5eed"} {
		if strings.Contains(record.Stack, word) {
			t.Fatalf("diagnostic stack exposes argument word %s", word)
		}
	}
	if !strings.Contains(record.Stack, "goroutine "+id+" [") || !strings.Contains(record.Stack, ".holdDiagnosticMarker()") {
		t.Fatalf("sanitized stack lost required holder identity %s", id)
	}
	for _, line := range strings.Split(raw, "\n") {
		if strings.HasPrefix(line, "created by ") && !strings.Contains(record.Stack, line) {
			t.Fatalf("sanitized stack lost %q", line)
		}
	}
}

//go:noinline
func descendForDiagnostic(depth int, block <-chan struct{}) {
	if depth > 0 {
		descendForDiagnostic(depth-1, block)
		return
	}
	<-block
}

func TestDiagnosticSnapshotAcceptsDeepGoroutine(t *testing.T) {
	block := make(chan struct{})
	done := make(chan struct{})
	go func() {
		defer close(done)
		descendForDiagnostic(120, block)
	}()
	deadline := time.Now().Add(5 * time.Second)
	for {
		buffer := make([]byte, 8<<20)
		count := runtime.Stack(buffer, true)
		if strings.Contains(string(buffer[:count]), " frames elided...") {
			break
		}
		if time.Now().After(deadline) {
			close(block)
			<-done
			t.Fatal("deep goroutine never produced an elision line")
		}
		time.Sleep(time.Millisecond)
	}
	payload, err := diagnosticSnapshot("deep_stack_test")
	close(block)
	<-done
	if err != nil {
		t.Fatalf("diagnostic snapshot rejected a deep goroutine: %v", err)
	}
	var record diagnosticRecord
	if err := json.Unmarshal(payload, &record); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(record.Stack, " frames elided...") || !strings.Contains(record.Stack, ".descendForDiagnostic()") {
		t.Fatalf("deep snapshot lost its elision line or deep frame:\n%s", record.Stack)
	}
	path := filepath.Join(t.TempDir(), "deep.jsonl")
	if code := writeDiagnosticRecord(path, "deep_stack_test"); code != CodeOK {
		t.Fatalf("DiagnosticRecord with a deep goroutine returned code=%d (%v)", code, code)
	}
	if _, err := os.Stat(path); err != nil {
		t.Fatalf("DiagnosticRecord with a deep goroutine wrote no file: %v", err)
	}
}

func TestDiagnosticSnapshot(t *testing.T) {
	payload, err := diagnosticSnapshot("unit_test")
	if err != nil {
		t.Fatal(err)
	}
	var record diagnosticRecord
	if err := json.Unmarshal(payload, &record); err != nil {
		t.Fatal(err)
	}
	if record.Stage != "unit_test" || !strings.Contains(record.Stack, "goroutine ") {
		t.Fatalf("diagnostic record stage=%q stack_bytes=%d", record.Stage, len(record.Stack))
	}
}

func TestRegistryOpenFailureAndStatusMapping(t *testing.T) {
	calls := 0
	registry := newRegistry(func(Config) (clientTransport, string, Code) {
		calls++
		if calls == 1 {
			return nil, "", CodeKeyMismatch
		}
		return newFakeTransport(), "verified-server", CodeOK
	})
	if _, _, code := registry.OpenClient(fakeConfig()); code != CodeKeyMismatch {
		t.Fatalf("mismatch code=%v", code)
	}
	client, _, code := registry.OpenClient(fakeConfig())
	if code != CodeOK {
		t.Fatalf("open after failure=%v", code)
	}
	if code := registry.CloseClient(client); code != CodeOK {
		t.Fatal(code)
	}
	invalid := fakeConfig()
	invalid.Timeout = 0
	if _, _, code := registry.OpenClient(invalid); code != CodeInvalidArgument {
		t.Fatalf("invalid timeout=%v", code)
	}
	if got := statusForError(context.DeadlineExceeded); got != CodeTimeout {
		t.Fatalf("deadline status=%v", got)
	}
	if got := statusForError(io.EOF); got != CodeEOF {
		t.Fatalf("EOF status=%v", got)
	}
	if got := statusForError(net.ErrClosed); got != CodeClosed {
		t.Fatalf("closed status=%v", got)
	}
	if got := statusForError(errors.New("native secret must stay internal")); got != CodeTransport {
		t.Fatalf("transport status=%v", got)
	}
}
