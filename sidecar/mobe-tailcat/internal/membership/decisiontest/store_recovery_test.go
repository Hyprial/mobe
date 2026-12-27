package decisiontest

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/tailscale/tailcat"
	"tailscale.com/types/key"
)

func readFileBytes(t *testing.T, path string) []byte {
	t.Helper()
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func requireInvalidStore(t *testing.T, path string, self membership.Sender, data []byte) {
	t.Helper()
	writePrivate(t, path, data)
	if ds, err := membership.OpenDecisionStore(path, self); err == nil {
		ds.Close()
		t.Fatal("accepted invalid store")
	} else {
		requireCode(t, err, "MEMBERSHIP_STORE_INVALID")
	}
	if !bytes.Equal(readFileBytes(t, path), data) {
		t.Fatal("refusal rewrote the store")
	}
}

func TestConsumedWithdrawalSurvivesReopen(t *testing.T) {
	path, self := seedAuthority(t, "tn")
	ds := openDecisionStore(t, path, self)
	peer, master, server := consumedKeys()
	p := membership.CreateParams{
		OperationID: "issue", TailnetID: "tn", SpaceID: "sub", ExpiresAtMs: time.Now().Add(time.Minute).UnixMilli(),
		BoundOwner: "owner", BoundSubject: "uid", BoundClientPublic: peer,
	}
	inv, err := ds.Create(p)
	ds.Close()
	if err != nil {
		t.Fatal(err)
	}
	var root map[string]any
	if err := json.Unmarshal(readFileBytes(t, path), &root); err != nil {
		t.Fatal(err)
	}
	tn := mapAt(t, root, "tailnets", "tn")
	row := mapAt(t, tn, "invites", inv.InviteID)
	row["state"], row["owner"], row["deviceId"] = membership.InviteStateRedeemed, "owner", "device"
	row["peer"], row["masterPublic"], row["serverPublic"] = peer, master, server
	requireInvalidStore(t, path, self, mustJSONBytes(t, root))
	members := mapAt(t, tn, "members")
	consumer := membership.Member{
		Owner: "owner", DeviceID: "device", MasterPublic: master, ServerPublic: server,
		Revision: 1, State: "active", ClientPublicByServer: map[string]string{self.ServerPublic: peer},
	}
	members["device"] = consumer
	row["serverPublic"] = newNodeKey()
	requireInvalidStore(t, path, self, mustJSONBytes(t, root))
	row["serverPublic"] = server
	writePrivate(t, path, mustJSONBytes(t, root))
	ds = openDecisionStore(t, path, self)
	if replay, err := ds.Create(p); err != nil || replay != inv {
		t.Fatalf("replay after consumption: %v", err)
	}
	w := membership.WithdrawParams{OperationID: "withdraw", TailnetID: "tn", InviteID: inv.InviteID, Generation: p.OperationID}
	got, err := ds.Withdraw(w)
	ds.Close()
	want := membership.WithdrawResult{
		TailnetID: "tn", SpaceID: "sub", InviteID: inv.InviteID, Generation: p.OperationID,
		State: membership.InviteStateWithdrawn, Withdrawn: true, Consumed: true,
		Owner: "owner", DeviceID: "device", Peer: peer, MasterPublic: master, ServerPublic: server,
	}
	if err != nil || got != want {
		t.Fatalf("consumed withdrawal: %v", err)
	}
	good := readFileBytes(t, path)
	if err := json.Unmarshal(good, &root); err != nil {
		t.Fatal(err)
	}
	result := mapAt(t, root, "operations", "withdraw", "result")
	result["withdrawn"] = false
	requireInvalidStore(t, path, self, mustJSONBytes(t, root))
	result["withdrawn"], result["deviceId"] = true, "other"
	requireInvalidStore(t, path, self, mustJSONBytes(t, root))
	writePrivate(t, path, good)
	ds = openDecisionStore(t, path, self)
	if replay, err := ds.Withdraw(w); err != nil || replay != want || !bytes.Equal(readFileBytes(t, path), good) {
		t.Fatalf("withdrawal replay after restart: %v", err)
	}
}

func TestDecisionStoreLockAuthorityAndFailedCommit(t *testing.T) {
	path, self := seedAuthority(t, "tn")
	before := readFileBytes(t, path)
	other := self
	other.DeviceID = "other"
	p := membership.CreateParams{OperationID: "create", TailnetID: "tn", SpaceID: "sub", ExpiresAtMs: time.Now().Add(time.Minute).UnixMilli()}
	ds := openDecisionStore(t, path, other)
	_, err := ds.Create(p)
	requireCode(t, err, "AUTHORITY_REQUIRED")
	_, err = ds.Decisions("tn", "")
	requireCode(t, err, "AUTHORITY_REQUIRED")
	ds.Close()
	ds = openDecisionStore(t, path, self)
	if v7, err := membership.Open(path, self, nil, nil); err == nil {
		v7.Close()
		t.Fatal("two writers acquired the same store")
	} else {
		requireCode(t, err, "MEMBERSHIP_STORE_INVALID")
	}
	if err := os.Rename(path, path+".saved"); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(path, 0700); err != nil {
		t.Fatal(err)
	}
	inv, err := ds.Create(p)
	requireCode(t, err, "MEMBERSHIP_STORE_INVALID")
	if inv != (membership.InviteV3{}) {
		t.Fatal("failed commit returned an invitation")
	}
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(path+".saved", path); err != nil {
		t.Fatal(err)
	}
	_, err = ds.Decisions("tn", "")
	requireCode(t, err, "MEMBERSHIP_STORE_INVALID")
	_, err = ds.Create(p)
	requireCode(t, err, "MEMBERSHIP_STORE_INVALID")
	ds.Close()
	ds = openDecisionStore(t, path, self)
	if _, out := mustStoreDecisions(t, ds, "tn"); len(out.Decisions) != 0 || !bytes.Equal(readFileBytes(t, path), before) {
		t.Fatal("failed commit changed durable decisions")
	}
	if _, err := ds.Create(p); err != nil {
		t.Fatal(err)
	}
}

func TestMemberKeepsTombstoneAcrossRestart(t *testing.T) {
	identity := func(id string) membership.Sender {
		server := key.NewNode().Public()
		info := tailcat.ConnInfo{ServerPublic: tailcat.NodePublic{NodePublic: server}, RegionID: 1}
		return membership.Sender{Owner: "owner-" + id, DeviceID: id, MasterPublic: newNodeKey(), ServerPublic: server.String(), Address: string(info.Addr())}
	}
	row := func(s membership.Sender) membership.Member {
		return membership.Member{
			Owner: s.Owner, DeviceID: s.DeviceID, MasterPublic: s.MasterPublic, ServerPublic: s.ServerPublic, Address: s.Address,
			ClientPublicByServer: map[string]string{}, State: "active", Revision: 1,
		}
	}
	a, b, c := identity("a"), identity("b"), identity("c")
	path := filepath.Join(t.TempDir(), "state", "membership.json")
	open := func() *membership.Manager {
		m, err := membership.Open(path, b, func(string) (string, error) { return a.MasterPublic, nil }, nil)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(m.Close)
		return m
	}
	execute := func(m *membership.Manager, op string, params any) json.RawMessage {
		raw, err := m.Execute(context.Background(), membership.Request{V: 8, Op: op, RequestID: "test", Params: mustJSONBytes(t, params)})
		if err != nil {
			t.Fatalf("%s: %v", op, err)
		}
		return raw
	}
	authority := membership.Authority{
		Owner: a.Owner, DeviceID: a.DeviceID, MasterPublic: a.MasterPublic, ServerPublic: a.ServerPublic, Address: a.Address, ControlPort: 7448,
	}
	m := open()
	execute(m, "membership-init", membership.InitParams{
		OperationID: "init", TailnetID: "tn", Authority: authority,
		Migration: membership.Migration{Source: "directory-0.5.5", SourceDigest: "digest", Completed: true}, Members: []membership.Member{},
	})
	roster := membership.Roster{TailnetID: "tn", Authority: authority, Revision: 1, Members: []membership.Member{row(a), row(b), row(c)}, LeaseSeconds: 300}
	if err := m.ApplyRoster(roster, time.Now()); err != nil {
		t.Fatal(err)
	}
	removed := row(c)
	removed.State, removed.Revision, removed.Address = "tombstone", 2, ""
	roster.Revision, roster.Members = 2, []membership.Member{row(a), row(b), removed}
	if err := m.ApplyRoster(roster, time.Now()); err != nil {
		t.Fatal(err)
	}
	m.Close()
	var status membership.Status
	if err := json.Unmarshal(execute(open(), "membership-status", map[string]string{"tailnetId": "tn"}), &status); err != nil {
		t.Fatal(err)
	}
	table := status.Tailnets[0]
	if table.MemberReady {
		t.Fatal("a restart renewed the lease")
	}
	states := map[string]string{}
	for _, member := range table.Members {
		states[member.DeviceID] = member.State
	}
	if states["b"] != "active" || states["c"] != "tombstone" {
		t.Fatal("restart lost the removal", states)
	}
}
