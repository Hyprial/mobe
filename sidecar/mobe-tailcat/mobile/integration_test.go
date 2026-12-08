// Public Client API acceptance for established relay loss, blocked-read
// preemption, bounded close, real goroutine teardown and same-server recovery.
// The only forced-DERP mutation under test lives in Open; the isolated server
// uses real UDP sockets to keep the independently tracked server defect apart.
package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"runtime"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/mobile/internal/diagnostic"
	"tailscale.com/envknob"
)

const integrationPort = 18091

type helperProcess struct {
	cmd    *exec.Cmd
	stdin  io.WriteCloser
	reader *bufio.Reader
	config helperConfig
}

func TestClientCloseAfterEstablishedRelayLoss(t *testing.T) {
	t.Setenv("IN_TS_TEST", "true")
	t.Setenv("TS_DEBUG_NEVER_DIRECT_UDP", "")
	t.Setenv("TS_DEBUG_ALWAYS_USE_DERP", "")
	envknob.Setenv("IN_TS_TEST", "true")
	helper := startWP5Helper(t)
	baseline := tailcatGoroutineIDs()
	client, err := Open(Config{
		Address: helper.config.Address, ClientPrivate: helper.config.ClientPrivate,
		ExpectedServerPublic: helper.config.ExpectedServerPublic,
		ForceDERP:            true, Timeout: 20 * time.Second,
	})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	connection, err := client.Dial(ctx, integrationPort)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := connection.Write([]byte{'w'}); err != nil {
		t.Fatal(err)
	}
	var ack [1]byte
	if _, err := io.ReadFull(connection, ack[:]); err != nil || ack[0] != 'a' {
		t.Fatalf("initial exchange: err=%v ack=%q", err, ack[0])
	}
	if err := connection.SetDeadline(time.Now().Add(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	if _, err := connection.Write([]byte{'q'}); err != nil {
		t.Fatal(err)
	}
	if _, err := io.ReadFull(connection, ack[:]); err != nil || ack[0] != 's' {
		t.Fatalf("online control exchange: err=%v response=%q", err, ack[0])
	}
	if err := connection.SetDeadline(time.Time{}); err != nil {
		t.Fatal(err)
	}
	assertHasNewTailcatGoroutines(t, baseline)
	helper.command(t, "stop")
	if err := connection.SetDeadline(time.Now().Add(1500 * time.Millisecond)); err != nil {
		t.Fatal(err)
	}
	if _, err := connection.Write([]byte{'q'}); err == nil {
		count, readErr := connection.Read(ack[:])
		if readErr == nil {
			t.Fatalf("old stream completed relay-loss request: count=%d response=%q", count, ack[:count])
		}
	}
	offlineDone := make(chan error, 1)
	go func() {
		probe, openErr := Open(Config{
			Address: helper.config.Address, ClientPrivate: helper.config.ClientPrivate,
			ExpectedServerPublic: helper.config.ExpectedServerPublic,
			ForceDERP:            true, Timeout: 5 * time.Second,
		})
		if probe != nil {
			_ = probe.Close()
		}
		offlineDone <- openErr
	}()
	select {
	case err := <-offlineDone:
		if err == nil {
			t.Fatal("offline probe unexpectedly opened after the only relay stopped")
		}
	case <-time.After(7 * time.Second):
		stack := make([]byte, 1<<20)
		count := runtime.Stack(stack, true)
		t.Fatalf("offline probe Open did not return after Ping deadline\n%s", stack[:count])
	}
	if err := connection.SetDeadline(time.Time{}); err != nil {
		t.Fatal(err)
	}
	readResult := make(chan error, 1)
	readID := make(chan string, 1)
	go func() {
		readID <- currentGoroutineID()
		_ = connection.SetReadDeadline(time.Now().Add(30 * time.Second))
		_, readErr := connection.Read(ack[:])
		readResult <- readErr
	}()
	waitForBlockedRead(t, <-readID)
	closed := make(chan error, 1)
	started := time.Now()
	go func() { closed <- client.Close() }()
	select {
	case err := <-closed:
		if err != nil {
			t.Fatal(err)
		}
		if elapsed := time.Since(started); elapsed > 5*time.Second {
			t.Fatalf("close took %s", elapsed)
		}
	case <-time.After(5 * time.Second):
		stack := make([]byte, 1<<20)
		count := runtime.Stack(stack, true)
		t.Fatalf("client Close did not return within five seconds after relay loss\n%s", stack[:count])
	}
	select {
	case err := <-readResult:
		if err == nil {
			t.Fatal("blocked read stayed successful after relay loss and close")
		}
		var networkError net.Error
		if errors.Is(err, os.ErrDeadlineExceeded) || errors.As(err, &networkError) && networkError.Timeout() {
			t.Fatalf("blocked read used its own deadline instead of close preemption: %v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("blocked read did not return after client Close")
	}
	assertNoNewTailcatGoroutines(t, baseline)
	if err := connection.Close(); err != nil && !errors.Is(err, net.ErrClosed) {
		t.Fatal(err)
	}
	helper.command(t, "start")
	before := helper.command(t, "metrics")
	secondBaseline := tailcatGoroutineIDs()
	recoveryCtx, recoveryCancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer recoveryCancel()
	recovered, err := Open(Config{
		Address: helper.config.Address, ClientPrivate: helper.config.ClientPrivate,
		ExpectedServerPublic: helper.config.ExpectedServerPublic,
		ForceDERP:            true, Timeout: 20 * time.Second,
	})
	if err != nil {
		t.Fatal(err)
	}
	second, err := recovered.Dial(recoveryCtx, integrationPort)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := second.Write([]byte{'w'}); err != nil {
		t.Fatal(err)
	}
	if _, err := io.ReadFull(second, ack[:]); err != nil || ack[0] != 'a' {
		t.Fatalf("recovery exchange: err=%v ack=%q", err, ack[0])
	}
	closeWriter, ok := second.(interface{ CloseWrite() error })
	if !ok {
		t.Fatal("Tailcat stream does not support CloseWrite")
	}
	if err := closeWriter.CloseWrite(); err != nil {
		t.Fatal(err)
	}
	response, err := io.ReadAll(second)
	if err != nil || string(response) != "r" {
		t.Fatalf("recovery response=%q err=%v", response, err)
	}
	if err := recovered.Close(); err != nil {
		t.Fatal(err)
	}
	if err := second.Close(); err != nil && !errors.Is(err, net.ErrClosed) {
		t.Fatal(err)
	}
	assertNoNewTailcatGoroutines(t, secondBaseline)
	after := helper.command(t, "metrics")
	if after.Received <= before.Received || after.Sent <= before.Sent {
		t.Fatalf("restarted DERP counters did not grow: before=%+v after=%+v", before, after)
	}
	quit := helper.command(t, "quit")
	if quit.Completed != 1 {
		t.Fatalf("completed exchanges=%d, want 1", quit.Completed)
	}
}

func TestClientRejectsWrongIntroductionBeforeRelay(t *testing.T) {
	t.Setenv("IN_TS_TEST", "true")
	envknob.Setenv("IN_TS_TEST", "true")
	helper := startWP5Helper(t)
	before := helper.command(t, "metrics")
	client, err := Open(Config{
		Address: helper.config.Address, ClientPrivate: helper.config.ClientPrivate,
		ExpectedServerPublic: "nodekey:invalid", ForceDERP: true, Timeout: time.Second,
	})
	if client != nil {
		_ = client.Close()
		t.Fatal("wrong introduction opened")
	}
	if !errors.Is(err, errKeyMismatch) || statusForError(err) != CodeKeyMismatch {
		t.Fatalf("wrong introduction code=%v err=%v", statusForError(err), err)
	}
	after := helper.command(t, "metrics")
	if after.Received != before.Received || after.Sent != before.Sent {
		t.Fatalf("local introduction rejection generated relay traffic: before=%+v after=%+v", before, after)
	}
	helper.command(t, "quit")
}

func TestClientRejectsUnadmittedClient(t *testing.T) {
	t.Setenv("IN_TS_TEST", "true")
	envknob.Setenv("IN_TS_TEST", "true")
	helper := startWP5Helper(t)
	before := helper.command(t, "metrics")
	client, err := Open(Config{
		Address: helper.config.Address, ClientPrivate: helper.config.UnadmittedClientPrivate,
		ExpectedServerPublic: helper.config.ExpectedServerPublic,
		ForceDERP:            true, Timeout: 1500 * time.Millisecond,
	})
	if client != nil {
		_ = client.Close()
		t.Fatal("server admitted a client with an unapproved derived key")
	}
	if errors.Is(err, errKeyMismatch) {
		t.Fatalf("correct introduction was misreported as local key mismatch: %v", err)
	}
	if code := statusForError(err); code != CodeTimeout {
		t.Fatalf("unadmitted client code=%v err=%v", code, err)
	}
	after := helper.command(t, "metrics")
	if after.Received <= before.Received || after.Sent <= before.Sent {
		t.Fatalf("unadmitted rejection produced no relay traffic: before=%+v after=%+v", before, after)
	}
	quit := helper.command(t, "quit")
	if quit.Completed != 0 {
		t.Fatalf("unadmitted client completed exchanges=%d", quit.Completed)
	}
}

func TestHelperRejectsEmptyExchange(t *testing.T) {
	t.Setenv("IN_TS_TEST", "true")
	envknob.Setenv("IN_TS_TEST", "true")
	helper := startWP5Helper(t)
	client, err := Open(Config{
		Address: helper.config.Address, ClientPrivate: helper.config.ClientPrivate,
		ExpectedServerPublic: helper.config.ExpectedServerPublic, ForceDERP: true, Timeout: 10 * time.Second,
	})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	connection, err := client.Dial(ctx, integrationPort)
	if err != nil {
		t.Fatal(err)
	}
	if err := connection.(interface{ CloseWrite() error }).CloseWrite(); err != nil {
		t.Fatal(err)
	}
	response, err := io.ReadAll(connection)
	if err != nil || len(response) != 0 {
		t.Fatalf("empty stream response=%q err=%v", response, err)
	}
	if err := connection.Close(); err != nil && !errors.Is(err, net.ErrClosed) {
		t.Fatal(err)
	}
	if err := client.Close(); err != nil {
		t.Fatal(err)
	}
	quit := helper.command(t, "quit")
	if quit.Completed != 0 {
		t.Fatalf("empty stream completed exchanges=%d, want 0", quit.Completed)
	}
}

func TestClientImmediateReopen(t *testing.T) {
	t.Setenv("IN_TS_TEST", "true")
	envknob.Setenv("IN_TS_TEST", "true")
	helper := startWP5Helper(t)
	config := Config{
		Address: helper.config.Address, ClientPrivate: helper.config.ClientPrivate,
		ExpectedServerPublic: helper.config.ExpectedServerPublic,
		ForceDERP:            true, Timeout: 10 * time.Second,
	}
	for attempt := 1; attempt <= 2; attempt++ {
		client, err := Open(config)
		if err != nil {
			t.Fatalf("open %d: %v", attempt, err)
		}
		ctx, cancel := context.WithTimeout(context.Background(), config.Timeout)
		connection, err := client.Dial(ctx, integrationPort)
		cancel()
		if err != nil {
			t.Fatalf("dial %d after native close returned: %v", attempt, err)
		}
		if _, err := connection.Write([]byte{'w'}); err != nil {
			t.Fatal(err)
		}
		var ack [1]byte
		if _, err := io.ReadFull(connection, ack[:]); err != nil || ack[0] != 'a' {
			t.Fatalf("acknowledgement %d=%q err=%v", attempt, ack, err)
		}
		if err := connection.(interface{ CloseWrite() error }).CloseWrite(); err != nil {
			t.Fatal(err)
		}
		response, err := io.ReadAll(connection)
		if err != nil || string(response) != "r" {
			t.Fatalf("response %d=%q err=%v", attempt, response, err)
		}
		if err := connection.Close(); err != nil {
			t.Fatal(err)
		}
		if err := client.Close(); err != nil {
			t.Fatal(err)
		}
	}
	quit := helper.command(t, "quit")
	if quit.Completed != 2 {
		t.Fatalf("completed exchanges=%d, want 2", quit.Completed)
	}
}

func TestRegistryImmediateReopen(t *testing.T) {
	t.Setenv("IN_TS_TEST", "true")
	envknob.Setenv("IN_TS_TEST", "true")
	helper := startWP5Helper(t)
	registry := NewRegistry()
	config := Config{
		Address: helper.config.Address, ClientPrivate: helper.config.ClientPrivate,
		ExpectedServerPublic: helper.config.ExpectedServerPublic,
		ForceDERP:            true, Timeout: 10 * time.Second,
	}
	for attempt := 1; attempt <= 2; attempt++ {
		client, public, code := registry.OpenClient(config)
		if code != CodeOK || public != config.ExpectedServerPublic {
			t.Fatalf("open %d code=%v public match=%v", attempt, code, public == config.ExpectedServerPublic)
		}
		stream, code := registry.Dial(client, integrationPort, 5*time.Second)
		if code != CodeOK {
			t.Fatalf("dial %d code=%v", attempt, code)
		}
		if count, code := registry.Write(stream, []byte{'w'}, time.Second); code != CodeOK || count != 1 {
			t.Fatalf("write %d count=%d code=%v", attempt, count, code)
		}
		var ack [1]byte
		if count, code := registry.Read(stream, ack[:], time.Second); code != CodeOK || count != 1 || ack[0] != 'a' {
			t.Fatalf("ack %d count=%d code=%v value=%q", attempt, count, code, ack)
		}
		if code := registry.CloseWrite(stream); code != CodeOK {
			t.Fatal(code)
		}
		var response [1]byte
		if count, code := registry.Read(stream, response[:], time.Second); code != CodeOK || count != 1 || response[0] != 'r' {
			t.Fatalf("response %d count=%d code=%v value=%q", attempt, count, code, response)
		}
		if _, code := registry.Read(stream, response[:], time.Second); code != CodeEOF {
			t.Fatalf("EOF %d code=%v", attempt, code)
		}
		if code := registry.CloseStream(stream); code != CodeOK {
			t.Fatal(code)
		}
		closed := make(chan Code, 2)
		go func() { closed <- registry.CloseClient(client) }()
		go func() { closed <- registry.CloseClient(client) }()
		for range 2 {
			if code := <-closed; code != CodeOK {
				t.Fatal(code)
			}
		}
	}
	quit := helper.command(t, "quit")
	if quit.Completed != 2 {
		t.Fatalf("completed exchanges=%d, want 2", quit.Completed)
	}
}

func TestRustABIDataPlane(t *testing.T) {
	binary := os.Getenv("WP5_RUST_ABI_BIN")
	if binary == "" {
		t.Skip("explicit Rust ABI executable was not selected")
	}
	t.Setenv("IN_TS_TEST", "true")
	t.Setenv("TS_DEBUG_NEVER_DIRECT_UDP", "")
	t.Setenv("TS_DEBUG_ALWAYS_USE_DERP", "")
	envknob.Setenv("IN_TS_TEST", "true")
	helper := startWP5Helper(t)
	runRustABI(t, helper, binary)
	if directory := os.Getenv("WP5_SMOKE_DIAGNOSTIC_DIR"); directory != "" {
		verifyRustDiagnosticRecords(t, directory)
	}
	quit := helper.command(t, "quit")
	if quit.Completed != 2 {
		t.Fatalf("Rust ABI completed exchanges=%d, want 2", quit.Completed)
	}
}

func verifyRustDiagnosticRecords(t *testing.T, directory string) {
	t.Helper()
	expected := map[string][2]int{
		"open": {1, 0}, "dial": {1, 1}, "close_before": {1, 0}, "close_after": {0, 0},
	}
	records := make(map[string]diagnosticRecord, len(expected))
	for stage, counts := range expected {
		payload, err := os.ReadFile(directory + "/" + stage + ".jsonl")
		if err != nil {
			t.Fatal(err)
		}
		var record diagnosticRecord
		if err := json.Unmarshal(payload, &record); err != nil {
			t.Fatalf("diagnostic stage=%s decode=%v", stage, err)
		}
		if record.Stage != stage || record.Clients != counts[0] || record.Streams != counts[1] || !strings.Contains(record.Stack, "goroutine ") {
			t.Fatalf("diagnostic stage=%s clients=%d streams=%d stack_bytes=%d", stage, record.Clients, record.Streams, len(record.Stack))
		}
		sanitized, err := diagnostic.SanitizeStack(record.Stack)
		if err != nil || sanitized != record.Stack {
			t.Fatalf("diagnostic stage=%s contains malformed or unredacted call arguments: %v", stage, err)
		}
		info, err := os.Stat(directory + "/" + stage + ".jsonl")
		if err != nil {
			t.Fatalf("diagnostic stage=%s stat: %v", stage, err)
		}
		if !info.Mode().IsRegular() || info.Mode().Perm() != 0o600 {
			t.Fatalf("diagnostic stage=%s file mode=%v", stage, info.Mode())
		}
		records[stage] = record
	}
	if err := checkDiagnosticLifecycle(records["open"], records["close_before"], records["close_after"]); err != nil {
		t.Fatal(err)
	}
}

func diagnosticEngineIDs(stack string) map[string]string {
	engines := tailcatGoroutineIDsFromStack(stack)
	for id, block := range engines {
		if !strings.Contains(block, "tailscale.com/wgengine") && !strings.Contains(block, "wireguard-go") {
			delete(engines, id)
		}
	}
	return engines
}

func checkDiagnosticLifecycle(open, before, after diagnosticRecord) error {
	for stage, record := range map[string]diagnosticRecord{"open": open, "close_before": before, "close_after": after} {
		if !strings.Contains(record.Stack, "goroutine ") {
			return fmt.Errorf("diagnostic %s stack is empty or malformed", stage)
		}
	}
	engines := diagnosticEngineIDs(open.Stack)
	for id, block := range diagnosticEngineIDs(before.Stack) {
		engines[id] = block
	}
	if len(engines) < 4 {
		return fmt.Errorf("diagnostic open union close_before engine control=%d", len(engines))
	}
	closed := diagnosticEngineIDs(after.Stack)
	for id, block := range engines {
		if _, remains := closed[id]; remains {
			return fmt.Errorf("diagnostic engine goroutine %s remained after Close:\n%s", id, block)
		}
	}
	return nil
}

func TestDiagnosticLifecycleRejectsDialOnlyEngine(t *testing.T) {
	open := diagnosticRecord{Stage: "open", Stack: diagnosticTestEngineStack("1", "2", "3", "4")}
	before := diagnosticRecord{Stage: "close_before", Stack: diagnosticTestEngineStack("1", "2", "3", "4", "99")}
	after := diagnosticRecord{Stage: "close_after", Stack: diagnosticTestEngineStack("99")}
	if err := checkDiagnosticLifecycle(open, before, after); err == nil || !strings.Contains(err.Error(), "99") {
		t.Fatalf("Dial-only engine escaped lifecycle oracle: %v", err)
	}
	after.Stack = "goroutine 20 [running]:\nmain.diagnosticSnapshot()\n\tmain/export.go:1 +0x1\n"
	if err := checkDiagnosticLifecycle(open, before, after); err != nil {
		t.Fatalf("lifecycle positive control failed: %v", err)
	}
}

func diagnosticTestEngineStack(ids ...string) string {
	blocks := make([]string, 0, len(ids))
	for _, id := range ids {
		blocks = append(blocks, "goroutine "+id+" [IO wait]:\ntailscale.com/wgengine.(*Engine).Run()\n\ttailscale.com/wgengine/engine.go:1 +0x1")
	}
	return strings.Join(blocks, "\n\n") + "\n"
}

func runRustABI(t *testing.T, helper *helperProcess, binary string) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 45*time.Second)
	defer cancel()
	command := exec.CommandContext(ctx, binary)
	forceDERP := os.Getenv("WP5_SMOKE_FORCE_DERP")
	if forceDERP == "" {
		forceDERP = "0"
	}
	command.Env = append(os.Environ(),
		"WP5_SMOKE_ADDRESS="+helper.config.Address,
		"WP5_SMOKE_PRIVATE="+helper.config.ClientPrivate,
		"WP5_SMOKE_EXPECTED="+helper.config.ExpectedServerPublic,
		"WP5_SMOKE_PORT="+strconv.Itoa(integrationPort),
		"WP5_SMOKE_FORCE_DERP="+forceDERP,
	)
	var stderr bytes.Buffer
	command.Stderr = &stderr
	output, err := command.Output()
	if err != nil {
		quit := helper.command(t, "quit")
		t.Fatalf("Rust ABI smoke: err=%v stdout=%s stderr=%s completed=%d", err, output, stderr.String(), quit.Completed)
	}
	t.Logf("Rust ABI stages:\n%s", stderr.String())
	mode := "WP5_MODE force_derp=true"
	if forceDERP == "0" {
		mode = "WP5_MODE force_derp=false"
	}
	if !strings.Contains(stderr.String(), mode) {
		t.Fatalf("Rust ABI smoke did not confirm the requested relay mode %q: stderr=%s", mode, stderr.String())
	}
	if strings.TrimSpace(string(output)) != "WP5_RUST_ABI_PASS" {
		t.Fatalf("Rust ABI smoke stdout=%s", output)
	}
}

func startWP5Helper(t *testing.T) *helperProcess {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	cmd := exec.CommandContext(ctx, os.Args[0], "-test.run=^TestWP5HelperProcess$")
	cmd.Env = append(os.Environ(),
		"WP5_HELPER=1", "IN_TS_TEST=true", "TS_DEBUG_NEVER_DIRECT_UDP=true",
		"TS_DEBUG_ALWAYS_USE_DERP=", "WP5_DERP_PORT="+freeTCPPort(t), "WP5_STUN_PORT="+freeUDPPort(t),
	)
	stdin, err := cmd.StdinPipe()
	if err != nil {
		cancel()
		t.Fatal(err)
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		cancel()
		t.Fatal(err)
	}
	cmd.Stderr = os.Stderr
	if err := cmd.Start(); err != nil {
		cancel()
		t.Fatal(err)
	}
	helper := &helperProcess{cmd: cmd, stdin: stdin, reader: bufio.NewReader(stdout)}
	t.Cleanup(func() {
		_ = stdin.Close()
		cancel()
		_ = cmd.Wait()
	})
	line, err := helper.reader.ReadBytes('\n')
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(line, &helper.config); err != nil {
		t.Fatalf("helper startup decode failed: type=%T length=%d", err, len(line))
	}
	return helper
}

func (h *helperProcess) command(t *testing.T, command string) helperEvent {
	t.Helper()
	if _, err := fmt.Fprintln(h.stdin, command); err != nil {
		t.Fatal(err)
	}
	line, err := h.reader.ReadBytes('\n')
	if err != nil {
		t.Fatal(err)
	}
	var event helperEvent
	if err := json.Unmarshal(line, &event); err != nil {
		t.Fatalf("helper %s response: %s", command, line)
	}
	return event
}

func freeTCPPort(t *testing.T) string {
	t.Helper()
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	port := listener.Addr().(*net.TCPAddr).Port
	if err := listener.Close(); err != nil {
		t.Fatal(err)
	}
	return strconv.Itoa(port)
}

func freeUDPPort(t *testing.T) string {
	t.Helper()
	connection, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	port := connection.LocalAddr().(*net.UDPAddr).Port
	if err := connection.Close(); err != nil {
		t.Fatal(err)
	}
	return strconv.Itoa(port)
}

func currentGoroutineID() string {
	buffer := make([]byte, 128)
	count := runtime.Stack(buffer, false)
	fields := strings.Fields(string(buffer[:count]))
	if len(fields) < 2 {
		return ""
	}
	return fields[1]
}

func waitForBlockedRead(t *testing.T, id string) {
	t.Helper()
	if id == "" {
		t.Fatal("read goroutine has no ID")
	}
	deadline := time.Now().Add(3 * time.Second)
	for {
		buffer := make([]byte, 4<<20)
		count := runtime.Stack(buffer, true)
		for _, block := range strings.Split(string(buffer[:count]), "\n\n") {
			if !strings.HasPrefix(block, "goroutine "+id+" [") {
				continue
			}
			header, _, _ := strings.Cut(block, "\n")
			blocked := strings.Contains(header, "IO wait") || strings.Contains(header, "chan receive") || strings.Contains(header, "select")
			if blocked && strings.Contains(block, ".Read(") {
				return
			}
		}
		if time.Now().After(deadline) {
			t.Fatalf("read goroutine %s was not observably pending before Close\n%s", id, buffer[:count])
		}
		time.Sleep(10 * time.Millisecond)
	}
}

func tailcatGoroutineIDs() map[string]string {
	buffer := make([]byte, 4<<20)
	count := runtime.Stack(buffer, true)
	return tailcatGoroutineIDsFromStack(string(buffer[:count]))
}

func tailcatGoroutineIDsFromStack(stack string) map[string]string {
	result := make(map[string]string)
	for _, block := range strings.Split(stack, "\n\n") {
		if !strings.Contains(block, "tailcat") && !strings.Contains(block, "tailscale") && !strings.Contains(block, "wireguard") {
			continue
		}
		header, _, _ := strings.Cut(block, "\n")
		fields := strings.Fields(header)
		if len(fields) >= 2 {
			result[fields[1]] = block
		}
	}
	return result
}

func assertHasNewTailcatGoroutines(t *testing.T, baseline map[string]string) {
	t.Helper()
	active := 0
	for id, stack := range tailcatGoroutineIDs() {
		_, existed := baseline[id]
		engineStack := strings.Contains(stack, "tailscale.com/wgengine") || strings.Contains(stack, "wireguard-go")
		if !existed && engineStack {
			active++
		}
	}
	if active < 4 {
		t.Fatalf("active client engine goroutine control is too small: %d", active)
	}
}

func assertNoNewTailcatGoroutines(t *testing.T, baseline map[string]string) {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for {
		current := tailcatGoroutineIDs()
		var leaked []string
		for id, stack := range current {
			if _, existed := baseline[id]; !existed {
				leaked = append(leaked, stack)
			}
		}
		if len(leaked) == 0 {
			return
		}
		if time.Now().After(deadline) {
			t.Fatalf("Tailcat goroutines remained after Close:\n%s", strings.Join(leaked, "\n\n"))
		}
		time.Sleep(20 * time.Millisecond)
	}
}
