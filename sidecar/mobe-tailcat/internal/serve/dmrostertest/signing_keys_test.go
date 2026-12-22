// Signing keys through real sidecars over Tailcat (#1768). The version test runs
// released binaries against this tree, every sidecar as its own process: set
// MOBE_TEST_OLD_SIDECARS to their absolute paths, separated by ':'. Without it
// that test is skipped, which is not a pass.
package dmrostertest

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/labrelay"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/proto"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/serve"
)

type process struct {
	t       *testing.T
	name    string
	dir     string
	mu      sync.Mutex
	writer  *json.Encoder
	seats   []map[string]string
	diag    strings.Builder
	events  chan proto.Event
	stop    func()
	self    membership.Authority
	created int
}

func (p *process) Write(data []byte) (int, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.diag.Write(data)
}

func (p *process) send(fields map[string]any) {
	p.mu.Lock()
	defer p.mu.Unlock()
	fields["v"] = proto.Version
	if err := p.writer.Encode(fields); err != nil {
		p.t.Errorf("%s: %v", p.name, err)
	}
}

func (p *process) read(output io.Reader) {
	defer close(p.events)
	reader := json.NewDecoder(output)
	for {
		var event proto.Event
		if reader.Decode(&event) != nil {
			return
		}
		if event.Event == "dm-roster-read" {
			p.mu.Lock()
			seats := p.seats
			p.mu.Unlock()
			go p.send(map[string]any{"op": "dm-roster-description", "requestId": event.RequestID,
				"description": map[string]any{"scopeRevision": strings.Repeat("a", 64), "seats": seats}})
			continue
		}
		p.events <- event
	}
}

func (p *process) answer(id string) proto.Event {
	p.t.Helper()
	timeout := time.After(20 * time.Second)
	for {
		select {
		case event, ok := <-p.events:
			if !ok {
				p.t.Fatalf("%s stopped", p.name)
			}
			if event.RequestID == id && event.State != "Starting" {
				return event
			}
		case <-timeout:
			p.t.Fatalf("%s: no answer to %s", p.name, id)
		}
	}
}

func (p *process) ask(op string, params any) proto.Event {
	p.t.Helper()
	p.created++
	id := op + "-" + string(rune('a'+p.created%26))
	p.send(map[string]any{"op": op, "requestId": id, "params": params})
	return p.answer(id)
}

func (p *process) must(op string, params any) json.RawMessage {
	p.t.Helper()
	event := p.ask(op, params)
	if event.Event == "error" {
		p.t.Fatalf("%s %s: %s", p.name, op, event.Code)
	}
	return event.Data
}

func launch(t *testing.T, relay *labrelay.Relay, name, dir, binary string) *process {
	t.Helper()
	p := &process{t: t, name: name, dir: dir, events: make(chan proto.Event, 256)}
	keyFile := filepath.Join(dir, "key")
	if _, err := os.Stat(keyFile); os.IsNotExist(err) {
		if err := os.Chmod(dir, 0700); err != nil {
			t.Fatal(err)
		}
		if _, err := keys.Generate(keyFile, false); err != nil {
			t.Fatal(err)
		}
	}
	commands, input := io.Pipe()
	output, results := io.Pipe()
	p.writer = json.NewEncoder(input)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	if binary == "" {
		go func() { done <- serve.Run(ctx, commands, results, p); results.Close() }()
	} else {
		child := exec.CommandContext(ctx, binary, "forward")
		child.Stdin, child.Stdout, child.Stderr = commands, results, p
		child.WaitDelay = time.Second
		go func() { done <- child.Run(); results.Close() }()
	}
	go p.read(output)
	p.stop = sync.OnceFunc(func() {
		p.send(map[string]any{"op": "down"})
		input.Close()
		select {
		case <-done:
		case <-time.After(8 * time.Second):
			t.Errorf("%s did not stop", name)
		}
		cancel()
		output.Close()
	})
	t.Cleanup(p.stop)
	address := filepath.Join(dir, "address")
	p.send(map[string]any{"op": "up", "requestId": "up", "owner": name, "deviceId": name + "-node", "keyFile": keyFile, "addressFile": address,
		"inboundTarget": "unix:" + filepath.Join(dir, "inbound"), "membershipStore": filepath.Join(dir, "tailnet", "membership.json"), "derp": relay.Config()})
	running := p.answer("up")
	if running.Event != "state" {
		t.Fatalf("%s up: %s %s", name, running.Code, running.Message)
	}
	raw, err := os.ReadFile(address)
	if err != nil {
		t.Fatal(err)
	}
	p.self = membership.Authority{Owner: name, DeviceID: name + "-node", MasterPublic: running.ClientPublic, ServerPublic: running.ServerPublic,
		Address: strings.TrimSpace(string(raw)), ControlPort: 7448}
	return p
}

func (p *process) found() {
	p.t.Helper()
	pin := p.self
	p.must("membership-init", membership.InitParams{OperationID: "start", TailnetID: "root", Authority: pin,
		Migration: membership.Migration{Source: "new", Completed: true},
		Members: []membership.Member{{Owner: pin.Owner, DeviceID: pin.DeviceID, MasterPublic: pin.MasterPublic, ServerPublic: pin.ServerPublic,
			ClientPublicByServer: map[string]string{}, Address: pin.Address, State: "active", Revision: 1}}})
}

func (p *process) admit(peer *process) {
	p.t.Helper()
	peer.send(map[string]any{"op": "derive-client-key", "requestId": "derive", "serverPublic": p.self.ServerPublic})
	derived := peer.answer("derive")
	var created struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	if err := json.Unmarshal(p.must("invite-create", membership.CreateParams{OperationID: "issue", TailnetID: "root", SpaceID: "root", BoundOwner: peer.self.Owner,
		BoundSubject: "ou_2222222222222222", BoundClientPublic: derived.ClientPublic, ExpiresAtMs: time.Now().Add(5 * time.Minute).UnixMilli()}), &created); err != nil {
		p.t.Fatal(err)
	}
	peer.must("invite-redeem", membership.RedeemParams{OperationID: "redeem", Invite: created.Invite})
	p.mu.Lock()
	p.seats = []map[string]string{
		{"deviceId": p.self.DeviceID, "uid": "u.ou_1111111111111111", "addedAt": "first", "aclAddedAt": "one"},
		{"deviceId": peer.self.DeviceID, "uid": "u.ou_2222222222222222", "addedAt": "second", "aclAddedAt": "two"},
	}
	p.mu.Unlock()
}

var plain = map[string]any{"tailnetId": "root", "spaceId": "root"}
var keyed = map[string]any{"tailnetId": "root", "spaceId": "root", "signingKeys": true}

func handed(p *process, fill byte) membership.SigningKey {
	p.t.Helper()
	key := membership.SigningKey{DeviceID: p.self.DeviceID, DeviceUID: strings.Repeat(string("0123456789abcdef"[fill]), 32),
		PublicKey: base64.StdEncoding.EncodeToString(slices.Repeat([]byte{fill}, 32))}
	p.must("signing-key-set", map[string]string{"deviceUid": key.DeviceUID, "publicKey": key.PublicKey})
	return key
}

func (p *process) waitKeys(want ...membership.SigningKey) {
	p.t.Helper()
	last := ""
	for end := time.Now().Add(10 * time.Second); time.Now().Before(end); time.Sleep(200 * time.Millisecond) {
		event := p.ask("dm-roster", keyed)
		var out membership.DMRoster
		if event.Event != "error" && json.Unmarshal(event.Data, &out) == nil && out.SigningKeys != nil && slices.Equal(*out.SigningKeys, want) {
			return
		}
		last = event.Code + " " + string(event.Data)
	}
	p.t.Fatalf("%s never read the expected keys: %s", p.name, last)
}

func (p *process) healthy() {
	p.t.Helper()
	var s membership.Status
	if err := json.Unmarshal(p.must("membership-status", membership.FetchParams{TailnetID: "root"}), &s); err != nil {
		p.t.Fatal(err)
	}
	if s.Tailnets[0].Code != nil || !s.Tailnets[0].MemberReady {
		p.t.Fatalf("%s has a network error: %+v", p.name, s.Tailnets[0])
	}
}

func TestSigningKeysOverTailcat(t *testing.T) {
	relay := labrelay.Start(t)
	auth, peer := launch(t, relay, "founder", t.TempDir(), ""), launch(t, relay, "joiner", t.TempDir(), "")
	auth.found()
	auth.admit(peer)
	keys := []membership.SigningKey{handed(auth, 1), handed(peer, 2)}
	peer.waitKeys(keys...)
	auth.waitKeys(keys...)
	keys[1] = handed(peer, 3)
	peer.waitKeys(keys...)
	auth.stop()
	path := filepath.Join(auth.dir, "tailnet", "membership.json.signing-keys")
	if err := os.WriteFile(path, []byte("{"), 0600); err != nil {
		t.Fatal(err)
	}
	seats := auth.seats
	auth = launch(t, relay, "founder", auth.dir, "")
	auth.seats = seats
	auth.mu.Lock()
	notice := auth.diag.String()
	auth.mu.Unlock()
	if !strings.Contains(notice, "signing key file is damaged") {
		t.Fatalf("no notice about the damaged file: %q", notice)
	}
	peer.must("roster-fetch", membership.FetchParams{TailnetID: "root"})
	peer.waitKeys(keys[1])
}

func TestSigningKeysWithReleasedSidecars(t *testing.T) {
	list := os.Getenv("MOBE_TEST_OLD_SIDECARS")
	if list == "" {
		t.Skip("NOT VERIFIED: MOBE_TEST_OLD_SIDECARS is not set")
	}
	current := filepath.Join(t.TempDir(), "mobe-tailcat")
	if out, err := exec.Command("go", "build", "-o", current, "../../../cmd/mobe-tailcat").CombinedOutput(); err != nil {
		t.Fatalf("build: %v %s", err, out)
	}
	for _, old := range strings.Split(list, ":") {
		for _, newAuthority := range []bool{true, false} {
			role := "old-authority"
			if newAuthority {
				role = "old-member"
			}
			t.Run(filepath.Base(old)+"/"+role, func(t *testing.T) {
				t.Parallel()
				relay := labrelay.Start(t)
				binaries := []string{old, current}
				if newAuthority {
					binaries = []string{current, old}
				}
				auth, peer := launch(t, relay, "founder", t.TempDir(), binaries[0]), launch(t, relay, "joiner", t.TempDir(), binaries[1])
				auth.found()
				auth.admit(peer)
				peer.must("roster-fetch", membership.FetchParams{TailnetID: "root"})
				reads := peer.ask("dm-roster", plain)
				t.Logf("plain dm-roster before a key: event=%s code=%q", reads.Event, reads.Code)
				if newAuthority {
					key := handed(auth, 1)
					auth.waitKeys(key)
					after := peer.ask("dm-roster", plain)
					if after.Event != reads.Event || after.Code != reads.Code || strings.Contains(string(after.Data), "signingKeys") {
						t.Fatalf("an old member reads another roster: %s", after.Data)
					}
					peer.must("roster-fetch", membership.FetchParams{TailnetID: "root"})
					peer.healthy()
					seats := auth.seats
					auth.stop()
					if _, err := os.Stat(filepath.Join(auth.dir, "tailnet", "membership.json.signing-keys")); err != nil {
						t.Fatal(err)
					}
					auth = launch(t, relay, "founder", auth.dir, old)
					auth.seats = seats
					auth.healthy()
					peer.must("roster-fetch", membership.FetchParams{TailnetID: "root"})
					auth.stop()
					auth = launch(t, relay, "founder", auth.dir, current)
					auth.seats = seats
					auth.waitKeys(key)
					return
				}
				handed(peer, 2)
				time.Sleep(3 * time.Second)
				peer.healthy()
				if event := peer.ask("dm-roster", keyed); event.Code != "PEER_UPGRADE_REQUIRED" {
					t.Fatalf("keyed read from an old authority: %s %s", event.Event, event.Code)
				}
				if after := peer.ask("dm-roster", plain); after.Event != reads.Event || after.Code != reads.Code {
					t.Fatalf("plain read changed after the refusal: %s %s", after.Event, after.Code)
				}
				peer.must("roster-fetch", membership.FetchParams{TailnetID: "root"})
				peer.healthy()
			})
		}
	}
}
