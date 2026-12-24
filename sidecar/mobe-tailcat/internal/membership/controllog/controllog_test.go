// The sample lines below are the same literals the daemon's parser test reads
// (tests/daemon/forwarding/sidecar/test_forwarding_sidecar_controller.py).
// client() is a member of an authority's tailnet that has no roster yet.

package controllog_test

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/controllog"
	"github.com/tailscale/tailcat"
	"tailscale.com/types/key"
)

const (
	sampleRequest = `control-log request {"op":"roster-fetch","id":"9f86d081","stage":"dial","dialMs":0,"totalMs":0,"bytesReceived":0,"code":"AUTHORITY_UNREACHABLE"}`
	sampleServed  = `control-log served {"op":"none","id":"","frameMs":0,"answerMs":0,"code":"incomplete"}`
)

var milliseconds = regexp.MustCompile(`Ms":\d+`)

type lines chan string

func newLog() (*controllog.Log, lines) {
	out := make(lines, 256)
	return controllog.New(func(format string, args ...any) { out <- fmt.Sprintf(format, args...) }), out
}

func (l lines) next(t *testing.T) string {
	t.Helper()
	select {
	case line := <-l:
		return line
	case <-time.After(2 * time.Second):
		t.Fatal("no line")
		return ""
	}
}

func (l lines) none(t *testing.T) {
	t.Helper()
	select {
	case line := <-l:
		t.Fatalf("unexpected line: %s", line)
	case <-time.After(100 * time.Millisecond):
	}
}

func fields(t *testing.T, line, kind string) map[string]any {
	t.Helper()
	body, ok := strings.CutPrefix(line, "control-log "+kind+" ")
	var out map[string]any
	if !ok || json.Unmarshal([]byte(body), &out) != nil {
		t.Fatalf("not a %s line: %s", kind, line)
	}
	return out
}

func identity(name string) membership.Sender {
	server, master := key.NewNode(), key.NewNode()
	addr := tailcat.ConnInfo{ServerPublic: tailcat.NodePublic{NodePublic: server.Public()}, RegionID: 1}
	return membership.Sender{Owner: "owner-" + name, DeviceID: name, MasterPublic: master.Public().String(), ServerPublic: server.Public().String(), Address: string(addr.Addr())}
}

func open(t *testing.T, self membership.Sender, dial membership.Dial) *membership.Manager {
	t.Helper()
	derive := func(string) (string, error) { return key.NewNode().Public().String(), nil }
	m, err := membership.Open(filepath.Join(t.TempDir(), "state", "membership.json"), self, derive, dial)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(m.Close)
	return m
}

func encoded(t *testing.T, v any) json.RawMessage {
	t.Helper()
	data, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func client(t *testing.T, dial membership.Dial) *membership.Manager {
	t.Helper()
	a := identity("authority")
	m := open(t, identity("member"), dial)
	_, err := m.Execute(t.Context(), membership.Request{V: membership.ProtocolVersion, Op: "membership-init", RequestID: "init", Params: encoded(t, membership.InitParams{
		OperationID: "init", TailnetID: "tn",
		Authority: membership.Authority{Owner: a.Owner, DeviceID: a.DeviceID, MasterPublic: a.MasterPublic, ServerPublic: a.ServerPublic, Address: a.Address, ControlPort: 7448},
		Migration: membership.Migration{Source: "new", Completed: true}, Members: []membership.Member{},
	})})
	if err != nil {
		t.Fatal(err)
	}
	return m
}

func fetch(t *testing.T, m *membership.Manager, requestID string) error {
	t.Helper()
	_, err := m.Execute(t.Context(), membership.Request{V: membership.ProtocolVersion, Op: "roster-fetch", RequestID: requestID, Params: encoded(t, membership.FetchParams{TailnetID: "tn"})})
	return err
}

func pipeTo(serve func(net.Conn)) membership.Dial {
	return func(context.Context, membership.Authority) (net.Conn, error) {
		a, b := net.Pipe()
		go serve(b)
		return a, nil
	}
}

func TestAskingSideNamesTheStage(t *testing.T) {
	partial := `{"v":2,`
	cases := []struct {
		name, stage string
		bytes       int
		dial        membership.Dial
	}{
		{"dial", "dial", 0, func(context.Context, membership.Authority) (net.Conn, error) { return nil, errors.New("private") }},
		{"send", "send", 0, pipeTo(func(c net.Conn) { c.Close() })},
		{"reply", "reply", len(partial), pipeTo(func(c net.Conn) {
			defer c.Close()
			_, _ = bufio.NewReader(c).ReadString('\n')
			_, _ = c.Write([]byte(partial))
		})},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			m := client(t, tc.dial)
			log, out := newLog()
			m.SetControlLog(log)
			if fetch(t, m, "test") == nil {
				t.Fatal("fetch succeeded")
			}
			line := out.next(t)
			got := fields(t, line, "request")
			if got["op"] != "roster-fetch" || got["id"] != "9f86d081" || got["stage"] != tc.stage || got["bytesReceived"] != float64(tc.bytes) || got["code"] != "AUTHORITY_UNREACHABLE" {
				t.Fatalf("wrong line: %s", line)
			}
			if tc.name == "dial" && milliseconds.ReplaceAllString(line, `Ms":0`) != sampleRequest {
				t.Fatalf("sample differs: %s", line)
			}
		})
	}
}

func TestBothSidesUseOneIDAndCopyNoText(t *testing.T) {
	const private = "someone@example.com"
	server := open(t, identity("authority"), nil)
	serverLog, served := newLog()
	server.SetControlLog(serverLog)
	m := client(t, pipeTo(func(c net.Conn) { server.ServeControl(c, "peer-key") }))
	log, asked := newLog()
	m.SetControlLog(log)
	if fetch(t, m, private) == nil {
		t.Fatal("fetch succeeded")
	}
	request, answer := asked.next(t), served.next(t)
	a, b := fields(t, request, "request"), fields(t, answer, "served")
	if a["id"] != b["id"] || len(a["id"].(string)) != 8 || b["op"] != "roster-fetch" || b["code"] != a["code"] {
		t.Fatalf("sides disagree: %s / %s", request, answer)
	}
	for _, line := range []string{request, answer} {
		if strings.Contains(line, "someone") || strings.Contains(line, "peer-key") {
			t.Fatalf("foreign text: %s", line)
		}
	}
}

func TestRemoteCodeOfTheWrongFormIsOther(t *testing.T) {
	m := client(t, pipeTo(func(c net.Conn) {
		defer c.Close()
		frame, _ := bufio.NewReader(c).ReadBytes('\n')
		var r membership.Request
		_ = json.Unmarshal(frame, &r)
		_ = json.NewEncoder(c).Encode(membership.Response{V: r.V, Event: "error", RequestID: r.RequestID, Op: r.Op, Code: "someone@example.com"})
	}))
	log, out := newLog()
	m.SetControlLog(log)
	_ = fetch(t, m, "test")
	if line := out.next(t); fields(t, line, "request")["code"] != "OTHER" {
		t.Fatalf("remote code copied: %s", line)
	}
}

func TestAskingSideNeverLogsAFailureAsOK(t *testing.T) {
	for _, tc := range []struct{ name, event, code, want string }{
		{"error with OK", "error", "OK", "OTHER"},
		{"error without code", "error", "", "BAD_REQUEST"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			m := client(t, pipeTo(func(c net.Conn) {
				defer c.Close()
				frame, _ := bufio.NewReader(c).ReadBytes('\n')
				var r membership.Request
				_ = json.Unmarshal(frame, &r)
				_ = json.NewEncoder(c).Encode(membership.Response{V: r.V, Event: tc.event, RequestID: r.RequestID, Op: r.Op, Code: tc.code})
			}))
			log, out := newLog()
			m.SetControlLog(log)
			if fetch(t, m, "test") == nil {
				t.Fatal("fetch succeeded")
			}
			if line := out.next(t); fields(t, line, "request")["code"] != tc.want {
				t.Fatalf("want %s: %s", tc.want, line)
			}
		})
	}
}

func TestAnsweringSideNeverLogsAFailureAsOK(t *testing.T) {
	log, out := newLog()
	for _, tc := range []struct{ event, code, want string }{
		{"error", "OK", "OTHER"},
		{"error", "", "OTHER"},
		{"membership-result", "", "OK"},
	} {
		a, b := net.Pipe()
		go func() {
			_, _ = a.Write([]byte("request\n"))
			_, _ = bufio.NewReader(a).ReadString('\n')
		}()
		trace := log.Serve()
		conn := trace.Wrap(b)
		_, _ = bufio.NewReader(conn).ReadString('\n')
		trace.Request("roster-fetch", "test", nil)
		_ = json.NewEncoder(conn).Encode(membership.Response{V: membership.PeerVersion, Event: tc.event, RequestID: "test", Op: "roster-fetch", Code: tc.code})
		trace.Done()
		a.Close()
		b.Close()
		if line := out.next(t); fields(t, line, "served")["code"] != tc.want {
			t.Fatalf("%q %q: %s", tc.event, tc.code, line)
		}
	}
}

func TestAnsweringSideWithoutRequestOrAnswer(t *testing.T) {
	server := open(t, identity("authority"), nil)
	log, out := newLog()
	server.SetControlLog(log)

	a, b := net.Pipe()
	done := make(chan struct{})
	go func() { defer close(done); server.ServeControl(b, "peer") }()
	_, _ = a.Write([]byte(`{"v":2,`))
	a.Close()
	<-done
	if line := milliseconds.ReplaceAllString(out.next(t), `Ms":0`); line != sampleServed {
		t.Fatalf("incomplete: %s", line)
	}

	a, b = net.Pipe()
	done = make(chan struct{})
	go func() { defer close(done); server.ServeControl(b, "peer") }()
	_, _ = a.Write([]byte("{broken}\n"))
	a.Close()
	<-done
	line := out.next(t)
	if got := fields(t, line, "served"); got["op"] != "invalid" || got["code"] != "unwritable" {
		t.Fatalf("unwritable: %s", line)
	}
}

func TestAnswerReachesThePeerUnchanged(t *testing.T) {
	log, _ := newLog()
	a, b := net.Pipe()
	defer a.Close()
	defer b.Close()
	sent := []byte(`{"event":"membership-result","data":{"revision":1}}` + "\n")
	got := make(chan []byte, 1)
	go func() {
		data, _ := io.ReadAll(io.LimitReader(a, int64(len(sent))))
		got <- data
	}()
	n, err := log.Serve().Wrap(b).Write(sent)
	if err != nil || n != len(sent) {
		t.Fatalf("write: %d %v", n, err)
	}
	if data := <-got; !bytes.Equal(data, sent) {
		t.Fatalf("peer received %q", data)
	}
}

func TestOnlyFailedOrSlowLines(t *testing.T) {
	log, out := newLog()
	answer := func(op, frame string) {
		a, b := net.Pipe()
		go func() {
			_, _ = a.Write([]byte("request\n"))
			_, _ = bufio.NewReader(a).ReadString('\n')
		}()
		trace := log.Serve()
		conn := trace.Wrap(b)
		_, _ = bufio.NewReader(conn).ReadString('\n')
		trace.Request(op, "test", nil)
		_, _ = conn.Write([]byte(frame + "\n"))
		trace.Done()
		a.Close()
		b.Close()
	}
	answer("dm-roster", `{"event":"membership-result"}`)
	log.Ask("roster-fetch", "test").Done("")
	out.none(t)
	answer("dm-roster", `{"event":"error","code":"MEMBER_REVOKED"}`)
	if line := out.next(t); fields(t, line, "served")["code"] != "MEMBER_REVOKED" {
		t.Fatalf("failed dm-roster: %s", line)
	}
	log.Tune(time.Minute, 0)
	log.Ask("roster-fetch", "test").Done("")
	if line := out.next(t); fields(t, line, "request")["code"] != "OK" {
		t.Fatalf("slow success: %s", line)
	}
}

func TestLineBudgetAndLeftOutCount(t *testing.T) {
	log, out := newLog()
	log.Tune(500*time.Millisecond, time.Second)
	for range 70 {
		log.Ask("roster-fetch", "test").Done("INTERNAL")
	}
	for range 60 {
		fields(t, out.next(t), "request")
	}
	if line := out.next(t); line != `control-log omitted {"count":10}` {
		t.Fatalf("left out: %s", line)
	}
	out.none(t)
}

func TestStuckSinkKeepsOneLeftOutCount(t *testing.T) {
	release := make(chan struct{})
	out := make(lines, 512)
	log := controllog.New(func(format string, args ...any) {
		<-release
		out <- fmt.Sprintf(format, args...)
	})
	log.Tune(50*time.Millisecond, time.Second)
	const windows, each = 5, 70
	for range windows {
		for range each {
			log.Ask("roster-fetch", "test").Done("INTERNAL")
		}
		time.Sleep(60 * time.Millisecond)
	}
	close(release)
	for range 128 {
		fields(t, out.next(t), "request")
	}
	if got := fields(t, out.next(t), "omitted")["count"]; got != float64(windows*each-128) {
		t.Fatalf("left out: %v", got)
	}
	out.none(t)
}

func TestBlockedSinkDoesNotDelayARequest(t *testing.T) {
	block := make(chan struct{})
	defer close(block)
	log := controllog.New(func(string, ...any) { <-block })
	start := time.Now()
	for range 200 {
		log.Ask("roster-fetch", "test").Done("INTERNAL")
	}
	if time.Since(start) > time.Second {
		t.Fatal("a blocked sink delayed the caller")
	}
}
