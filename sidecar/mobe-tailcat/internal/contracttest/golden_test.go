// Package contracttest pins the repository's contract golden files for the
// mobe-tailcat protocol v7 (contract/sidecar-tailcat/golden/*.jsonl) to
// the proto package: every positive line must parse, every line in an
// invalid-* file must be rejected.
package contracttest

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/proto"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/serve"
)

const goldenDir = "../../../../contract/sidecar-tailcat/golden"

func TestContractGolden(t *testing.T) {
	entries, err := os.ReadDir(goldenDir)
	if err != nil {
		t.Fatalf("read golden dir: %v", err)
	}
	dir := t.TempDir()
	if err := os.Chmod(dir, 0700); err != nil {
		t.Fatal(err)
	}
	target, err := json.Marshal("unix:" + filepath.Join(dir, "app.sock"))
	if err != nil {
		t.Fatal(err)
	}
	checked := 0
	for _, entry := range entries {
		if entry.IsDir() || !strings.HasSuffix(entry.Name(), ".jsonl") {
			continue
		}
		data, err := os.ReadFile(filepath.Join(goldenDir, entry.Name()))
		if err != nil {
			t.Fatal(err)
		}
		negative := strings.HasPrefix(entry.Name(), "invalid-")
		for i, line := range bytes.Split(data, []byte("\n")) {
			line = bytes.TrimSpace(line)
			if len(line) == 0 {
				continue
			}
			checked++
			kind := lineKind(t, line)
			if negative {
				var err error
				if kind == "event" {
					_, err = proto.ParseEvent(line)
				} else {
					_, err = proto.ParseCommand(line)
				}
				if err == nil {
					t.Errorf("%s:%d: invalid line accepted: %s", entry.Name(), i+1, line)
				}
				continue
			}
			switch kind {
			case "command":
				// Materialize only the positive v2 fixture's directory in isolated state.
				line = bytes.ReplaceAll(line, []byte(`"unix:/run/mobe/app.sock"`), target)
				if _, err := proto.ParseCommand(line); err != nil {
					t.Errorf("%s:%d: command rejected: %v\n%s", entry.Name(), i+1, err, line)
				}
			case "event":
				if _, err := proto.ParseEvent(line); err != nil {
					t.Errorf("%s:%d: event rejected: %v\n%s", entry.Name(), i+1, err, line)
				}
			}
		}
	}
	if checked == 0 {
		t.Fatal("no golden lines checked")
	}
	t.Logf("checked %d golden lines", checked)
}

func lineKind(t *testing.T, line []byte) string {
	t.Helper()
	var probe struct {
		Op    string `json:"op"`
		Event string `json:"event"`
	}
	if err := json.Unmarshal(line, &probe); err != nil {
		return "command" // invalid JSON still exercises the command parser
	}
	if probe.Event != "" {
		return "event"
	}
	return "command"
}

func TestGoldenPinsDERPMapFields(t *testing.T) {
	commands, err := os.ReadFile(filepath.Join(goldenDir, "commands.jsonl"))
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Contains(commands, []byte(`"derpMapURL":"https://derpmap.hyprial.ai/map.json"`)) ||
		!bytes.Contains(commands, []byte(`"derpMapCacheDir"`)) {
		t.Fatal("golden commands do not pin the DERP map URL and cache dir")
	}
	events, err := os.ReadFile(filepath.Join(goldenDir, "events.jsonl"))
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Contains(events, []byte(`"derpMapSource":"configured"`)) ||
		!bytes.Contains(events, []byte(`"derpMapURL":"https://derpmap.hyprial.ai/map.json"`)) {
		t.Fatal("golden running events do not pin the DERP map source")
	}
}

func TestGoldenPinsMobileExposeCapabilityAndEvents(t *testing.T) {
	commands, err := os.ReadFile(filepath.Join(goldenDir, "commands.jsonl"))
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Contains(commands, []byte(`"op":"mobile-expose"`)) ||
		!bytes.Contains(commands, []byte(`"op":"mobile-unexpose"`)) {
		t.Fatal("golden commands do not pin mobile-expose and mobile-unexpose")
	}
	events, err := os.ReadFile(filepath.Join(goldenDir, "events.jsonl"))
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Contains(events, []byte(`"mobile-expose-v1"`)) ||
		!bytes.Contains(events, []byte(`"mobile-local-v1"`)) ||
		!bytes.Contains(events, []byte(`"event":"mobile-exposed"`)) ||
		!bytes.Contains(events, []byte(`"event":"mobile-unexposed"`)) {
		t.Fatal("golden events do not pin mobile capabilities and events")
	}
}

func exposeKeysCommandLine(t *testing.T, requestID string, count int) []byte {
	t.Helper()
	keys := make([]string, count)
	for i := range keys {
		keys[i] = fmt.Sprintf("nodekey:%064x", i+1)
	}
	rawKeys, err := json.Marshal(keys)
	if err != nil {
		t.Fatal(err)
	}
	return fmt.Appendf(nil, `{"v":%d,"op":"expose","requestId":%q,"port":8448,"target":"tcp:127.0.0.1:8081","proxyProtocol":"","admission":"keys","keys":%s}`, proto.Version, requestID, rawKeys)
}

func TestGoldenExposeKeysBound(t *testing.T) {
	invalidCommands, err := os.ReadFile(filepath.Join(goldenDir, "invalid-commands.jsonl"))
	if err != nil {
		t.Fatal(err)
	}
	if bytes.Contains(invalidCommands, []byte(`"r-over-cap"`)) {
		t.Fatal("invalid-commands.jsonl still contains literal r-over-cap row")
	}

	atCap := exposeKeysCommandLine(t, "r-at-cap", 4096)
	cmd, err := proto.ParseCommand(atCap)
	if err != nil {
		t.Fatalf("4096-key expose rejected: %v", err)
	}
	if cmd.Op != "expose" || cmd.Admission != proto.AdmissionKeys || len(cmd.Keys) != 4096 {
		t.Fatalf("unexpected 4096-key command: op=%q admission=%q keys=%d", cmd.Op, cmd.Admission, len(cmd.Keys))
	}

	overCap := exposeKeysCommandLine(t, "r-over-cap", 4097)
	const wantReason = "keys exceeds maximum of 4096 entries"
	if _, err := proto.ParseCommand(overCap); err == nil {
		t.Fatal("4097-key expose accepted")
	} else if !proto.IsProtocolError(err) || !strings.Contains(err.Error(), wantReason) {
		t.Fatalf("4097-key error = %v, want protocol error containing %q", err, wantReason)
	}

	var out bytes.Buffer
	if err := serve.Run(context.Background(), bytes.NewReader(append(overCap, '\n')), &out, io.Discard); err != nil {
		t.Fatalf("serve.Run: %v", err)
	}
	matched := false
	for _, rawLine := range bytes.Split(out.Bytes(), []byte("\n")) {
		rawLine = bytes.TrimSpace(rawLine)
		if len(rawLine) == 0 {
			continue
		}
		ev, err := proto.ParseEvent(rawLine)
		if err != nil {
			t.Fatalf("serve output failed ParseEvent: %v", err)
		}
		if ev.Event == "error" && ev.Code == proto.CodeBadRequest && ev.Op == "expose" && ev.RequestID == "r-over-cap" {
			matched = true
			break
		}
	}
	if !matched {
		t.Fatalf("serve did not emit BAD_REQUEST error for expose r-over-cap:\n%s", out.String())
	}
}
