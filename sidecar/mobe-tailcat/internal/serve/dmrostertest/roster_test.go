package dmrostertest

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/labrelay"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/proto"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/serve"
)

type node struct {
	writer  *json.Encoder
	results chan proto.Event
	self    membership.Authority
}

func (n *node) send(t *testing.T, fields map[string]any) {
	t.Helper()
	fields["v"] = proto.Version
	if err := n.writer.Encode(fields); err != nil {
		t.Fatal(err)
	}
}

func (n *node) request(t *testing.T, op, id string, params any) {
	t.Helper()
	n.send(t, map[string]any{"op": op, "requestId": id, "params": params})
}

func (n *node) expect(t *testing.T, name, id string) proto.Event {
	t.Helper()
	timeout := time.After(12 * time.Second)
	for {
		select {
		case ev, ok := <-n.results:
			if !ok || ev.Event == "error" {
				t.Fatalf("expected %s: code %s", name, ev.Code)
			}
			if ev.Event == name && (id == "" || ev.RequestID == id) {
				return ev
			}
		case <-timeout:
			t.Fatalf("timeout waiting for %s", name)
		}
	}
}

func start(t *testing.T, relay *labrelay.Relay, name string) *node {
	t.Helper()
	dir := t.TempDir()
	if err := os.Chmod(dir, 0700); err != nil {
		t.Fatal(err)
	}
	keyFile, addrFile := filepath.Join(dir, "key"), filepath.Join(dir, "address")
	if _, err := keys.Generate(keyFile, false); err != nil {
		t.Fatal(err)
	}
	commands, input := io.Pipe()
	output, results := io.Pipe()
	n := &node{writer: json.NewEncoder(input), results: make(chan proto.Event, 64)}
	ctx, cancel := context.WithCancel(t.Context())
	done := make(chan error, 1)
	go func() {
		done <- serve.Run(ctx, commands, results, io.Discard)
		results.Close()
	}()
	go func() {
		defer close(n.results)
		reader := json.NewDecoder(output)
		for {
			var event proto.Event
			if reader.Decode(&event) != nil {
				return
			}
			n.results <- event
		}
	}()
	t.Cleanup(func() {
		cancel()
		input.Close()
		select {
		case err := <-done:
			if err != nil {
				t.Error(err)
			}
		case <-time.After(5 * time.Second):
			t.Error("sidecar did not stop")
		}
		output.Close()
	})
	n.expect(t, "hello", "")
	n.send(t, map[string]any{
		"op": "up", "requestId": "up", "owner": name, "deviceId": name + "-node",
		"keyFile": keyFile, "addressFile": addrFile, "inboundTarget": "unix:" + filepath.Join(dir, "inbound"),
		"membershipStore": filepath.Join(dir, "tailnet", "membership.json"), "derp": relay.Config(),
	})
	running := n.expect(t, "state", "up")
	raw, err := os.ReadFile(addrFile)
	if err != nil {
		t.Fatal(err)
	}
	n.self = membership.Authority{Owner: name, DeviceID: name + "-node", MasterPublic: running.ClientPublic, ServerPublic: running.ServerPublic, Address: strings.TrimSpace(string(raw)), ControlPort: 7448}
	return n
}

func TestDMRosterOverTailcat(t *testing.T) {
	relay := labrelay.Start(t)
	auth, peer := start(t, relay, "founder"), start(t, relay, "joiner")
	pin := auth.self
	auth.request(t, "membership-init", "start", membership.InitParams{
		OperationID: "start", TailnetID: "root", Authority: pin, Migration: membership.Migration{Source: "new", Completed: true},
		Members: []membership.Member{{Owner: pin.Owner, DeviceID: pin.DeviceID, MasterPublic: pin.MasterPublic, ServerPublic: pin.ServerPublic, ClientPublicByServer: map[string]string{}, Address: pin.Address, State: "active", Revision: 1}},
	})
	auth.expect(t, "membership-result", "start")
	peer.send(t, map[string]any{"op": "derive-client-key", "requestId": "derive", "serverPublic": pin.ServerPublic})
	derived := peer.expect(t, "client-key-derived", "derive")
	auth.request(t, "invite-create", "create", membership.CreateParams{
		OperationID: "issue", TailnetID: "root", SpaceID: "root", BoundOwner: peer.self.Owner, BoundSubject: "ou_2222222222222222", BoundClientPublic: derived.ClientPublic, ExpiresAtMs: time.Now().Add(time.Minute).UnixMilli(),
	})
	var created struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	if err := json.Unmarshal(auth.expect(t, "membership-result", "create").Data, &created); err != nil {
		t.Fatal(err)
	}
	peer.request(t, "invite-redeem", "join", membership.RedeemParams{OperationID: "redeem", Invite: created.Invite})
	peer.expect(t, "membership-result", "join")
	var shared []byte
	params := membership.AdmissionFetchParams{TailnetID: "root", SpaceID: "root"}
	for _, caller := range []*node{auth, peer} {
		caller.request(t, "dm-roster", "lookup", params)
		callback := auth.expect(t, "dm-roster-read", "")
		var query struct {
			Requester string                   `json:"requesterDeviceId"`
			Query     membership.DMRosterQuery `json:"query"`
		}
		if err := json.Unmarshal(callback.Data, &query); err != nil || query.Requester != caller.self.DeviceID ||
			query.Query.Authority.MasterPublic != auth.self.MasterPublic || len(query.Query.Grants) != 1 ||
			query.Query.Grants[0].Decision.Peer != derived.ClientPublic || bytes.Contains(callback.Data, []byte(created.Invite.Token)) {
			t.Fatal("incorrect private callback")
		}
		auth.request(t, "membership-status", "concurrent", membership.FetchParams{TailnetID: "root"})
		auth.expect(t, "membership-result", "concurrent")
		auth.send(t, map[string]any{"op": "org-admission-description", "requestId": callback.RequestID, "description": nil})
		select {
		case rejected := <-auth.results:
			if rejected.Event != "error" || rejected.Code != proto.CodeBadRequest || rejected.RequestID != callback.RequestID {
				t.Fatalf("wrong callback rejection: %+v", rejected)
			}
		case <-time.After(4 * time.Second):
			t.Fatal("retired description was silently consumed")
		}
		auth.send(t, map[string]any{"op": "dm-roster-description", "requestId": callback.RequestID, "description": map[string]any{
			"scopeRevision": strings.Repeat("a", 64), "seats": []map[string]string{
				{"deviceId": auth.self.DeviceID, "uid": "u.ou_1111111111111111", "addedAt": "first", "aclAddedAt": "one"},
				{"deviceId": peer.self.DeviceID, "uid": "u.ou_2222222222222222", "addedAt": "second", "aclAddedAt": "two"},
			},
		}})
		result := caller.expect(t, "membership-result", "lookup")
		if result.Op != "dm-roster" || membership.ValidateResult(result.Op, result.Data) != nil || (shared != nil && !bytes.Equal(shared, result.Data)) {
			t.Fatal("authority/member mismatch")
		}
		shared = result.Data
	}
	auth.request(t, "dm-roster", "pending", params)
	auth.expect(t, "dm-roster-read", "")
	auth.send(t, map[string]any{"op": "down"})
	select {
	case ev := <-auth.results:
		if ev.RequestID != "pending" || ev.Event != "error" {
			t.Fatal("expected pending read cancellation")
		}
	case <-time.After(4 * time.Second):
		t.Fatal("stalled shutdown")
	}
	auth.expect(t, "exited", "")
}
