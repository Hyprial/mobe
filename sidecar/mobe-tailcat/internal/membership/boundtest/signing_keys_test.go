// Signing keys beside the roster (#1768): submission, storage and publication
// between real managers over in-memory control connections. The harness records
// every operation a device sends, and can make an authority answer like the
// version before this feature.
package boundtest

import (
	"bufio"
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/tailscale/tailcat"
	"go4.org/mem"
	"tailscale.com/types/key"
)

const rosterBefore = `{"tailnetId":"root","spaceId":"root","authorityDeviceId":"a","tailnetRevision":2,"scopeRevision":"cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc","revision":"2dfa3451e2ecaa747e6e602729c38978558985770ba0cae67611dc73c26d6143","members":[{"deviceId":"a","owner":"alice","masterPublic":"nodekey:97c3b10b4d6c133a78ea5dcc1cf6421d3f81ae37b1f628ce14ca6fce7730f333","serverPublic":"nodekey:73b2d8b76aa9b53660032bc8f5d8bee3a3ae4e3b3a7fd49ade81f7347a34aa68","uid":"u.alice-sub","addedAt":"at-u.alice-sub","aclAddedAt":"acl-u.alice-sub","revision":"2dfa3451e2ecaa747e6e602729c38978558985770ba0cae67611dc73c26d6143","state":"active"},{"deviceId":"b","owner":"bob","masterPublic":"nodekey:7f442fb4ecc9dd6cde4635881fbe2bb433b67b004935c4330d21e36f681a0e12","serverPublic":"nodekey:bce059bf5b2ab7a91f3e863acf0c84d3ebbe04ca8490094b052b5b15afab1743","uid":"u.bob-sub","addedAt":"at-u.bob-sub","aclAddedAt":"acl-u.bob-sub","revision":"2dfa3451e2ecaa747e6e602729c38978558985770ba0cae67611dc73c26d6143","state":"active"}]}`

const (
	rootSigningRevision  = "cba9b0f7ca68a412d1ae9e4c4e7c5d6521d83128d8ef5e710f00a4cb1ef2beae"
	childSigningRevision = "af8494efe43e84a792890118dd928e80b2ca5b9796fac6265cf66e48cfc37aa1"
)

type published struct {
	DeviceID  string `json:"deviceId"`
	DeviceUID string `json:"deviceUid"`
	PublicKey string `json:"publicKey"`
}

type rosterView struct {
	TailnetRevision uint64       `json:"tailnetRevision"`
	Revision        string       `json:"revision"`
	SigningRevision *string      `json:"signingRevision"`
	SigningKeys     *[]published `json:"signingKeys"`
}

type mesh struct {
	t       *testing.T
	mu      sync.Mutex
	ids     map[string]testIdentity
	nodes   map[string]*membership.Manager
	paths   map[string]string
	old     map[string]bool
	offline map[string]bool
	peer    map[string]string
	sent    []string
	budgets []time.Duration
	held    chan struct{}
	release chan struct{}
	pause   *deliveryPause
	answer  func(membership.Roster) membership.Roster
}

func newMesh(t *testing.T) *mesh {
	return &mesh{t: t, ids: map[string]testIdentity{}, nodes: map[string]*membership.Manager{}, paths: map[string]string{},
		old: map[string]bool{}, offline: map[string]bool{}, peer: map[string]string{}}
}

func fixedIdentity(owner, device string, seed byte) testIdentity {
	raw := func(b byte) key.NodePrivate {
		return key.NodePrivateFromRaw32(mem.B(bytes.Repeat([]byte{b}, 32)))
	}
	server, master := raw(seed), raw(seed+1)
	info := tailcat.ConnInfo{ServerPublic: tailcat.NodePublic{NodePublic: server.Public()}, RegionID: 1}
	return testIdentity{owner: owner, device: device, server: server, master: master, addr: string(info.Addr()),
		serverPub: server.Public().String(), masterPub: master.Public().String()}
}

func (n *mesh) dial(from testIdentity) membership.Dial {
	return func(ctx context.Context, pin membership.Authority) (net.Conn, error) {
		n.mu.Lock()
		target, offline, old := n.nodes[pin.DeviceID], n.offline[pin.DeviceID], n.old[pin.DeviceID]
		peer := n.peer[from.device]
		if offline || n.pause != nil {
			n.sent = append(n.sent, from.device+">"+pin.DeviceID+" dial")
		}
		if offline {
			end, _ := ctx.Deadline()
			n.budgets = append(n.budgets, time.Until(end))
		}
		n.mu.Unlock()
		if offline || target == nil {
			return nil, errors.New("offline")
		}
		if peer == "" {
			peer, _ = from.derive(pin.ServerPublic)
		}
		local, middle := net.Pipe()
		go n.relay(from.device, pin.DeviceID, middle, target, peer, old)
		n.pause.at("dial", from.device, pin.DeviceID)
		return local, nil
	}
}

func (n *mesh) relay(from, to string, conn net.Conn, target *membership.Manager, peer string, old bool) {
	defer conn.Close()
	reader := bufio.NewReader(conn)
	frame, err := reader.ReadBytes('\n')
	if err != nil {
		return
	}
	var r membership.Request
	_ = json.Unmarshal(frame, &r)
	keys := bytes.Contains(r.Params, []byte(`"signingKeys"`))
	name := from + ">" + to + " " + r.Op
	if keys {
		name += "+keys"
	}
	n.mu.Lock()
	n.sent = append(n.sent, name)
	held := n.held
	n.mu.Unlock()
	if old && (keys || r.Op == "member-signing-key") {
		if held != nil {
			held <- struct{}{}
			<-n.release
		}
		_ = json.NewEncoder(conn).Encode(membership.Response{V: membership.PeerVersion, Event: "error", RequestID: r.RequestID, Op: r.Op,
			Code: "BAD_REQUEST", Message: "Membership operation failed."})
		return
	}
	up, down := net.Pipe()
	defer up.Close()
	go target.ServeControl(down, peer)
	if _, err := up.Write(frame); err != nil {
		return
	}
	go func() { _, _ = io.Copy(up, reader) }()
	if r.Op == "roster-fetch" && n.answer != nil {
		var reply membership.Response
		var given membership.Roster
		if json.NewDecoder(up).Decode(&reply) == nil && json.Unmarshal(reply.Data, &given) == nil {
			reply.Data, _ = json.Marshal(n.answer(given))
			_ = json.NewEncoder(conn).Encode(reply)
		}
		return
	}
	if r.Op == "member-signing-key" && n.pause != nil {
		answer, err := bufio.NewReader(up).ReadBytes('\n')
		if err == nil && !n.pause.at("reply", from, to) {
			_, _ = conn.Write(answer)
		}
		return
	}
	if keys && held != nil {
		answer, _ := bufio.NewReader(up).ReadBytes('\n')
		held <- struct{}{}
		<-n.release
		_, _ = conn.Write(answer)
		return
	}
	_, _ = io.Copy(conn, up)
}

func (n *mesh) count(entry string) int {
	n.mu.Lock()
	defer n.mu.Unlock()
	total := 0
	for _, sent := range n.sent {
		if sent == entry {
			total++
		}
	}
	return total
}

func (n *mesh) open(id testIdentity) *membership.Manager {
	n.t.Helper()
	if n.paths[id.device] == "" {
		n.paths[id.device] = filepath.Join(n.t.TempDir(), "private", "membership.json")
	}
	m, err := membership.Open(n.paths[id.device], id.sender(), id.derive, n.dial(id))
	if err != nil {
		n.t.Fatalf("open %s: %v", id.device, err)
	}
	m.SetRedemptionKeys(id.master, id.server)
	n.t.Cleanup(m.Close)
	n.mu.Lock()
	n.ids[id.device], n.nodes[id.device] = id, m
	n.mu.Unlock()
	return m
}

func (n *mesh) reopen(device string) *membership.Manager {
	n.t.Helper()
	n.nodes[device].Close()
	return n.open(n.ids[device])
}

func (n *mesh) call(device, op string, params any) (json.RawMessage, error) {
	return n.nodes[device].Execute(context.Background(), membership.Request{V: membership.ProtocolVersion, Op: op, RequestID: "local", Params: mustJSON(n.t, params)})
}

func (n *mesh) run(device, op string, params any) json.RawMessage {
	n.t.Helper()
	data, err := n.call(device, op, params)
	if err != nil {
		n.t.Fatalf("%s %s: %v", device, op, err)
	}
	return data
}

func (n *mesh) found(id testIdentity) {
	n.t.Helper()
	n.open(id)
	n.create(id)
}

func (n *mesh) create(id testIdentity) {
	n.t.Helper()
	n.run(id.device, "membership-init", membership.InitParams{OperationID: "op-init", TailnetID: "root", Authority: id.authority(7448),
		Migration: membership.Migration{Source: "new", Completed: true},
		Members: []membership.Member{{Owner: id.owner, DeviceID: id.device, MasterPublic: id.masterPub, ServerPublic: id.serverPub,
			ClientPublicByServer: map[string]string{}, Address: id.addr, State: "active", Revision: 1}}})
}

func (n *mesh) join(authority string, id testIdentity, subject string, existing bool) {
	n.t.Helper()
	n.open(id)
	n.admit(authority, id, "root", subject, existing)
}

func (n *mesh) admit(authority string, id testIdentity, space, subject string, existing bool) {
	n.t.Helper()
	n.run(id.device, "invite-redeem", n.invitation(authority, id, space, subject, existing))
}

func (n *mesh) invitation(authority string, id testIdentity, space, subject string, existing bool) membership.RedeemParams {
	n.t.Helper()
	p := membership.CreateParams{OperationID: "issue-" + space + id.device, TailnetID: "root", SpaceID: space,
		ExpiresAtMs: time.Now().Add(15 * time.Minute).UnixMilli(), ExistingMember: existing}
	if subject != "" {
		p.BoundOwner, p.BoundSubject = id.owner, subject
		p.BoundClientPublic, _ = id.derive(n.ids[authority].serverPub)
	}
	var created struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	if err := json.Unmarshal(n.run(authority, "invite-create", p), &created); err != nil {
		n.t.Fatal(err)
	}
	return membership.RedeemParams{OperationID: "redeem-" + space + id.device, Invite: created.Invite}
}

func (n *mesh) seats(authority string, uids map[string]string) {
	devices := []string{}
	for device := range uids {
		devices = append(devices, device)
	}
	slices.Sort(devices)
	rows := []map[string]string{}
	for _, device := range devices {
		uid := uids[device]
		rows = append(rows, map[string]string{"deviceId": device, "uid": uid, "addedAt": "at-" + uid, "aclAddedAt": "acl-" + uid})
	}
	proof := mustJSON(n.t, map[string]any{"scopeRevision": strings.Repeat("c", 64), "seats": rows})
	n.nodes[authority].SetAdmissionDescriptionProvider(func(context.Context, membership.AdmissionRead, membership.Sender) (json.RawMessage, error) {
		return proof, nil
	})
}

var plainRead = map[string]any{"tailnetId": "root", "spaceId": "root"}
var keyedRead = map[string]any{"tailnetId": "root", "spaceId": "root", "signingKeys": true}

func (n *mesh) view(device string) rosterView {
	n.t.Helper()
	var out rosterView
	if err := json.Unmarshal(n.run(device, "dm-roster", keyedRead), &out); err != nil {
		n.t.Fatal(err)
	}
	if out.SigningRevision == nil || out.SigningKeys == nil {
		n.t.Fatal("signing keys were requested but not returned")
	}
	return out
}

func (n *mesh) expectKeys(device string, want ...published) rosterView {
	n.t.Helper()
	out := n.view(device)
	if !slices.Equal(*out.SigningKeys, want) {
		n.t.Fatalf("published to %s: %+v, want %+v", device, *out.SigningKeys, want)
	}
	return out
}

func (n *mesh) refresh(device string, times int) {
	for range times {
		n.nodes[device].Refresh(context.Background())
	}
}

func signingKey(device string, uid, public byte) published {
	return published{device, strings.Repeat(string("0123456789abcdef"[uid]), 32), base64.StdEncoding.EncodeToString(bytes.Repeat([]byte{public}, 32))}
}

func (n *mesh) hand(k published) {
	n.t.Helper()
	n.run(k.DeviceID, "signing-key-set", map[string]string{"deviceUid": k.DeviceUID, "publicKey": k.PublicKey})
}

func (n *mesh) status(device string) membership.TailnetStatus {
	n.t.Helper()
	var s membership.Status
	if err := json.Unmarshal(n.run(device, "membership-status", membership.FetchParams{TailnetID: "root"}), &s); err != nil {
		n.t.Fatal(err)
	}
	return s.Tailnets[0]
}

func pair(t *testing.T) *mesh {
	n := newMesh(t)
	n.found(fixedIdentity("alice", "a", 11))
	n.join("a", fixedIdentity("bob", "b", 21), "bob-sub", false)
	n.seats("a", map[string]string{"a": "u.alice-sub", "b": "u.bob-sub"})
	return n
}

func settled(t *testing.T) *mesh {
	n := pair(t)
	for _, device := range []string{"b", "a", "b", "a"} {
		n.refresh(device, 1)
	}
	return n
}

func TestRosterWithoutParameterKeepsItsBytes(t *testing.T) {
	n := pair(t)
	for _, device := range []string{"a", "b"} {
		if got := string(n.run(device, "dm-roster", plainRead)); got != rosterBefore {
			t.Fatalf("%s read changed:\n%s", device, got)
		}
	}
}

func (n *mesh) stored(device string) map[string]map[string]string {
	n.t.Helper()
	path := n.paths[device] + ".signing-keys"
	info, err := os.Stat(path)
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil || info.Mode().Perm() != 0600 {
		n.t.Fatalf("key file: %v", err)
	}
	data, err := os.ReadFile(path)
	var out struct {
		SchemaVersion int                                     `json:"schemaVersion"`
		Tailnets      map[string]map[string]map[string]string `json:"tailnets"`
	}
	if err != nil || json.Unmarshal(data, &out) != nil || out.SchemaVersion != 1 {
		n.t.Fatalf("key file is not schema 1: %s", data)
	}
	return out.Tailnets["root"]
}

func (n *mesh) submit(to string, k published) string {
	n.t.Helper()
	id := n.ids[k.DeviceID]
	conn, err := n.dial(id)(context.Background(), n.ids[to].authority(7448))
	if err != nil {
		n.t.Fatal(err)
	}
	defer conn.Close()
	sender := id.sender()
	_ = json.NewEncoder(conn).Encode(membership.Request{V: membership.PeerVersion, Op: "member-signing-key", RequestID: "k", Sender: &sender,
		Params: mustJSON(n.t, map[string]string{"tailnetId": "root", "deviceUid": k.DeviceUID, "publicKey": k.PublicKey})})
	var reply membership.Response
	if err := json.NewDecoder(conn).Decode(&reply); err != nil {
		n.t.Fatal(err)
	}
	if reply.Event == "membership-result" {
		var echo published
		if json.Unmarshal(reply.Data, &echo) != nil || echo != k {
			n.t.Fatalf("wrong echo: %s", reply.Data)
		}
	}
	return reply.Code
}

func (n *mesh) background(device string) {
	ctx, stop := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); n.nodes[device].Run(ctx) }()
	n.t.Cleanup(func() { stop(); <-done })
}

func (n *mesh) wait(entry string, want int) {
	n.t.Helper()
	for end := time.Now().Add(6 * time.Second); time.Now().Before(end); time.Sleep(20 * time.Millisecond) {
		if n.count(entry) >= want {
			break
		}
	}
	if got := n.count(entry); got != want {
		n.t.Fatalf("%s: %d, want %d", entry, got, want)
	}
}

func replicas(t *testing.T, unknown map[string]string, authorities []testIdentity, members ...testIdentity) *mesh {
	n := newMesh(t)
	all := append(slices.Clone(authorities), members...)
	names := []string{}
	for _, id := range authorities {
		names = append(names, id.device)
	}
	for _, id := range all {
		n.open(id)
		pin := authorities[0]
		if id.device == pin.device {
			pin = authorities[1]
		}
		n.run(id.device, "membership-init", membership.InitParams{OperationID: "init", TailnetID: "root", Authority: pin.authority(7448),
			Members: []membership.Member{}, Migration: membership.Migration{Source: "new", Completed: true}})
		roster := membership.Roster{TailnetID: "root", Authority: pin.authority(7448), Revision: 2, LeaseSeconds: 300}
		for _, row := range all {
			if unknown[id.device] == row.device {
				continue
			}
			keys := map[string]string{}
			for _, server := range all {
				keys[server.serverPub], _ = row.derive(server.serverPub)
			}
			roster.Members = append(roster.Members, membership.Member{Owner: row.owner, DeviceID: row.device, MasterPublic: row.masterPub,
				ServerPublic: row.serverPub, ClientPublicByServer: keys, Address: row.addr, State: "active", Revision: 2})
		}
		if err := n.nodes[id.device].ApplyRoster(roster, time.Now()); err != nil {
			t.Fatal(err)
		}
		n.run(id.device, "authority-set", map[string]any{"tailnetId": "root", "deviceIds": names})
	}
	return n
}

func TestSigningKeyIsPublishedAndReplacedWithoutARevision(t *testing.T) {
	n := settled(t)
	before := n.status("a").Revision
	plain := n.run("b", "dm-roster", plainRead)
	var old rosterView
	if err := json.Unmarshal(plain, &old); err != nil {
		t.Fatal(err)
	}
	empty := n.expectKeys("b")
	store := readBytes(t, n.paths["a"])
	changed := 0
	n.nodes["a"].SetHooks(func(string, uint64, string) { changed++ }, nil)
	alice, bob, next := signingKey("a", 1, 1), signingKey("b", 2, 2), signingKey("b", 2, 3)
	n.hand(alice)
	n.hand(bob)
	n.refresh("b", 1)
	if changed != 0 {
		t.Fatal("a submitted key reported a membership change")
	}
	n.refresh("a", 1)
	first := n.expectKeys("b", alice, bob)
	if *first.SigningRevision == *empty.SigningRevision || *first.SigningRevision != *n.expectKeys("a", alice, bob).SigningRevision {
		t.Fatal("signing revision does not identify the key list")
	}
	n.reopen("a")
	n.seats("a", map[string]string{"a": "u.alice-sub", "b": "u.bob-sub"})
	n.expectKeys("b", alice, bob)
	n.hand(next)
	n.refresh("b", 1)
	n.hand(alice)
	second := n.expectKeys("b", alice, next)
	for _, view := range []rosterView{empty, first, second} {
		if view.Revision != old.Revision || view.TailnetRevision != before {
			t.Fatal("a signing key changed a roster revision")
		}
	}
	if !bytes.Equal(plain, n.run("b", "dm-roster", plainRead)) || !bytes.Equal(store, readBytes(t, n.paths["a"])) || n.status("a").Revision != before {
		t.Fatal("a signing key changed the membership store or the plain roster")
	}
}

func readBytes(t *testing.T, path string) []byte {
	t.Helper()
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func TestSigningKeyRefusalsKeepWhatIsStored(t *testing.T) {
	n := settled(t)
	n.join("a", fixedIdentity("carol", "c", 31), "carol-sub", false)
	n.hand(signingKey("a", 1, 1))
	n.refresh("a", 1)
	bob := signingKey("b", 2, 2)
	if code := n.submit("a", bob); code != "" {
		t.Fatal(code)
	}
	kept := readBytes(t, n.paths["a"]+".signing-keys")
	n.ids["x"] = fixedIdentity("mallory", "x", 41)
	expect := func(k published, want string) {
		t.Helper()
		if code := n.submit("a", k); code != want {
			t.Fatalf("%+v: got %q, want %q", k, code, want)
		}
		if !bytes.Equal(kept, readBytes(t, n.paths["a"]+".signing-keys")) {
			t.Fatal("a refusal changed the stored keys")
		}
	}
	expect(signingKey("x", 9, 9), "MEMBER_UNKNOWN")
	expect(signingKey("c", 2, 9), "MEMBER_CONFLICT")
	expect(signingKey("c", 9, 2), "MEMBER_CONFLICT")
	expect(signingKey("c", 1, 9), "MEMBER_CONFLICT")
	n.peer["b"] = n.ids["x"].masterPub
	expect(signingKey("b", 2, 9), "MEMBER_CONFLICT")
	delete(n.peer, "b")
	for _, bad := range []published{{"b", strings.Repeat("A", 32), bob.PublicKey}, {"b", "22", bob.PublicKey},
		{"b", bob.DeviceUID, strings.TrimRight(bob.PublicKey, "=")}, {"b", bob.DeviceUID, bob.PublicKey[:42] + "J="}, {"b", bob.DeviceUID, ""}} {
		expect(bad, "BAD_REQUEST")
	}
	n.run("a", "member-revoke", membership.RevokeParams{OperationID: "revoke", TailnetID: "root", DeviceIDs: []string{"b"},
		ExpectedRevision: n.status("a").Revision, Confirmed: true, Reason: "test"})
	expect(signingKey("b", 2, 9), "MEMBER_REVOKED")
	n.seats("a", map[string]string{"a": "u.alice-sub", "c": "u.carol-sub"})
	n.expectKeys("a", signingKey("a", 1, 1))
	if code := n.submit("a", signingKey("c", 2, 9)); code != "" {
		t.Fatalf("a revoked device still held its deviceUid: %s", code)
	}
	if rows := n.stored("a"); len(rows) != 2 || rows["b"] != nil {
		t.Fatalf("revoked device still stored: %v", rows)
	}
}

func TestSameAccountTakesOverItsOldDevice(t *testing.T) {
	for name, subject := range map[string]string{"bound": "bob-sub", "unbound": ""} {
		for field, next := range map[string]published{"deviceUid": signingKey("b2", 2, 3), "publicKey": signingKey("b2", 3, 2)} {
			t.Run(name+"/"+field, func(t *testing.T) {
				n := newMesh(t)
				n.found(fixedIdentity("alice", "a", 11))
				n.join("a", fixedIdentity("bob", "b", 21), subject, false)
				n.join("a", fixedIdentity("bob", "b2", 31), "bob-sub", true)
				if code := n.submit("a", signingKey("b", 2, 2)); code != "" {
					t.Fatal(code)
				}
				if code := n.submit("a", next); code != "" {
					t.Fatalf("same account refused: %s", code)
				}
				rows := n.stored("a")
				if len(rows) != 1 || rows["b2"]["deviceUid"] != next.DeviceUID || rows["b2"]["publicKey"] != next.PublicKey {
					t.Fatalf("old device not replaced: %v", rows)
				}
			})
		}
	}
}

func TestOldAuthorityKeepsDirectMessages(t *testing.T) {
	n := settled(t)
	n.old["a"] = true
	n.hand(signingKey("b", 2, 2))
	n.refresh("b", 1)
	if n.count("b>a member-signing-key") != 1 {
		t.Fatal("nothing was submitted")
	}
	if s := n.status("b"); s.Code != nil || !s.MemberReady {
		t.Fatalf("a refused submission became a network error: %+v", s)
	}
	n.run("b", "dm-roster", plainRead)
}

func TestSubmissionScheduleCountsRefreshes(t *testing.T) {
	n := settled(t)
	n.hand(signingKey("b", 2, 2))
	n.refresh("b", 120)
	if got := n.count("b>a member-signing-key"); got != 2 {
		t.Fatalf("120 refreshes: %d submissions, want 2", got)
	}
}

func TestChangedKeyIsSubmittedAtOnce(t *testing.T) {
	n := settled(t)
	n.hand(signingKey("b", 2, 2))
	n.refresh("b", 1)
	n.background("b")
	n.wait("b>a member-signing-key", 1)
	time.Sleep(1500 * time.Millisecond)
	fetched := n.count("b>a roster-fetch")
	n.hand(signingKey("b", 2, 2))
	time.Sleep(1500 * time.Millisecond)
	n.wait("b>a member-signing-key", 1)
	n.hand(signingKey("b", 2, 3))
	n.wait("b>a member-signing-key", 2)
	if n.count("b>a roster-fetch") != fetched {
		t.Fatal("a changed key fetched the roster again")
	}
}

func TestOfflineAuthorityBacksOffWithinOneBudget(t *testing.T) {
	n := replicas(t, nil, []testIdentity{newIdentity(t, "alice", "a"), newIdentity(t, "alice", "d"), newIdentity(t, "alice", "e")}, newIdentity(t, "bob", "b"))
	n.offline["d"], n.offline["e"] = true, true
	n.hand(signingKey("b", 2, 2))
	n.refresh("b", 60)
	for entry, want := range map[string]int{"b>a member-signing-key": 1, "b>d dial": 6, "b>e dial": 6} {
		if got := n.count(entry); got != want {
			t.Errorf("%s: %d, want %d", entry, got, want)
		}
	}
	for i, budget := range n.budgets {
		if budget > 10*time.Second || (i%2 == 0 && budget > 5*time.Second) {
			t.Fatalf("attempt %d may take %v", i, budget)
		}
	}
}

func TestEveryAuthorityGetsTheKey(t *testing.T) {
	n := replicas(t, map[string]string{"d": "b"}, []testIdentity{newIdentity(t, "alice", "a"), newIdentity(t, "alice", "d")}, newIdentity(t, "bob", "b"), newIdentity(t, "carol", "c"))
	keys := map[string]published{"a": signingKey("a", 1, 1), "b": signingKey("b", 2, 2), "c": signingKey("c", 3, 3), "d": signingKey("d", 4, 4)}
	for _, device := range []string{"b", "c", "a", "d"} {
		n.hand(keys[device])
		n.refresh(device, 1)
	}
	for authority, want := range map[string][]string{"a": {"a", "b", "c", "d"}, "d": {"a", "c", "d"}} {
		rows := n.stored(authority)
		if len(rows) != len(want) {
			t.Errorf("%s stores %v, want %v", authority, rows, want)
		}
		for _, device := range want {
			if rows[device]["publicKey"] != keys[device].PublicKey || rows[device]["deviceUid"] != keys[device].DeviceUID {
				t.Errorf("%s has the wrong key for %s", authority, device)
			}
		}
	}
	for _, entry := range []string{"b>a member-signing-key", "b>d member-signing-key", "c>a member-signing-key", "c>d member-signing-key"} {
		if got := n.count(entry); got != 1 {
			t.Errorf("%s: %d, want 1", entry, got)
		}
	}
}

func TestOldAuthorityIsAskedForKeysOnceAnHour(t *testing.T) {
	n := settled(t)
	n.old["a"] = true
	read := func(want int) {
		t.Helper()
		if _, err := n.call("b", "dm-roster", keyedRead); membership.Code(err) != "PEER_UPGRADE_REQUIRED" {
			t.Fatalf("keyed read: %v", err)
		}
		if got := n.count("b>a dm-roster+keys"); got != want {
			t.Fatalf("%d requests, want %d", got, want)
		}
	}
	read(1)
	for range 59 {
		n.refresh("b", 1)
		read(1)
	}
	if s := n.status("b"); s.Code != nil {
		t.Fatalf("network error: %s", *s.Code)
	}
	n.run("b", "dm-roster", plainRead)
	n.refresh("b", 1)
	read(2)
}

func TestOnlyARemoteRefusalMeansOldAuthority(t *testing.T) {
	n := settled(t)
	n.seats("a", map[string]string{"a": "not-a-uid", "b": "u.bob-sub"})
	if _, err := n.call("b", "dm-roster", keyedRead); membership.Code(err) != "AUTHORITY_UNREACHABLE" {
		t.Fatalf("keyed remote read of a damaged proof: %v", err)
	}
	if _, err := n.call("b", "dm-roster", plainRead); membership.Code(err) != "BAD_REQUEST" {
		t.Fatalf("plain remote read of a damaged proof: %v", err)
	}
	if _, err := n.call("a", "dm-roster", keyedRead); membership.Code(err) != "BAD_REQUEST" {
		t.Fatalf("local keyed read of a damaged proof: %v", err)
	}
	n.seats("a", map[string]string{"a": "u.alice-sub", "b": "u.bob-sub"})
	n.expectKeys("b")
}

func TestDamagedKeyFileIsRepairedByItsMembers(t *testing.T) {
	n := settled(t)
	alice, bob := signingKey("a", 1, 1), signingKey("b", 2, 2)
	n.hand(alice)
	n.refresh("a", 1)
	n.hand(bob)
	n.refresh("b", 1)
	damage := func() {
		t.Helper()
		n.nodes["a"].Close()
		if err := os.WriteFile(n.paths["a"]+".signing-keys", []byte(`{"schemaVersion":1,"tail`), 0600); err != nil {
			t.Fatal(err)
		}
		n.open(n.ids["a"])
		n.seats("a", map[string]string{"a": "u.alice-sub", "b": "u.bob-sub"})
	}
	n.background("b")
	time.Sleep(200 * time.Millisecond)
	damage()
	n.expectKeys("b")
	n.wait("b>a member-signing-key", 2)
	n.expectKeys("b", bob)
	damage()
	n.expectKeys("b")
	n.expectKeys("b")
	time.Sleep(2500 * time.Millisecond)
	n.wait("b>a member-signing-key", 2)
}

func TestRefusedDeviceDoesNotResubmitWhenMissing(t *testing.T) {
	n := settled(t)
	alice := signingKey("a", 1, 1)
	n.hand(alice)
	n.refresh("a", 1)
	n.hand(signingKey("b", 1, 2))
	n.refresh("b", 1)
	n.background("b")
	n.expectKeys("b", alice)
	time.Sleep(2500 * time.Millisecond)
	n.wait("b>a member-signing-key", 1)
}

func (n *mesh) until(device string, want ...published) {
	n.t.Helper()
	for end := time.Now().Add(6 * time.Second); time.Now().Before(end); time.Sleep(20 * time.Millisecond) {
		if slices.Equal(*n.view(device).SigningKeys, want) {
			return
		}
	}
	n.expectKeys(device, want...)
}

func TestReadBeforeAChangedKeyIsSentKeepsTheRepair(t *testing.T) {
	n := settled(t)
	fetched := n.count("b>a roster-fetch")
	n.background("b")
	n.wait("b>a roster-fetch", fetched+1)
	time.Sleep(200 * time.Millisecond)
	first, next := signingKey("b", 2, 2), signingKey("b", 2, 3)
	n.hand(first)
	n.wait("b>a member-signing-key", 1)
	n.until("b", first)
	n.hand(next)
	n.expectKeys("b", first)
	n.wait("b>a member-signing-key", 2)
	n.until("b", next)
	if code := n.submit("a", signingKey("b", 2, 4)); code != "" {
		t.Fatal(code)
	}
	n.until("b", next)
	n.wait("b>a member-signing-key", 4)
	if n.count("b>a roster-fetch") != fetched+1 {
		t.Fatal("the test must stay within one refresh")
	}
}

func TestForgottenNetworkDropsItsKeys(t *testing.T) {
	n := settled(t)
	n.hand(signingKey("b", 2, 2))
	n.refresh("b", 1)
	n.run("b", "tailnet-forget", membership.ForgetParams{OperationID: "forget", TailnetID: "root", Left: true})
	n.run("b", "membership-init", membership.InitParams{OperationID: "again", TailnetID: "root", Authority: n.ids["a"].authority(7448),
		Members: []membership.Member{}, Migration: membership.Migration{Source: "new", Completed: true}})
	n.refresh("b", 1)
	if got := n.count("b>a member-signing-key"); got != 2 {
		t.Fatalf("%d submissions, want 2", got)
	}
}

func TestSigningKeyWire(t *testing.T) {
	k := signingKey("b", 2, 2)
	key := `"deviceUid":"` + k.DeviceUID + `","publicKey":"` + k.PublicKey + `"`
	sender := newIdentity(t, "bob", "b").sender()
	for _, tc := range []struct {
		op, params string
		remote, ok bool
	}{
		{"signing-key-set", key, false, true},
		{"signing-key-set", key, true, false},
		{"signing-key-set", key + `,"tailnetId":"root"`, false, false},
		{"signing-key-set", strings.ToUpper(key[:46]) + key[46:], false, false},
		{"member-signing-key", key + `,"tailnetId":"root"`, true, true},
		{"member-signing-key", key + `,"tailnetId":"root"`, false, false},
		{"member-signing-key", key, true, false},
		{"member-signing-key", key + `,"tailnetId":"root","uid":"u.x"`, true, false},
		{"dm-roster", `"tailnetId":"root","spaceId":"root","signingKeys":true`, false, true},
		{"dm-roster", `"tailnetId":"root","spaceId":"root","signingKeys":true`, true, true},
		{"dm-roster", `"tailnetId":"root","spaceId":"root","signingKeys":false`, false, false},
		{"dm-roster", `"tailnetId":"root","spaceId":"root","signingKeys":1`, false, false},
		{"org-admission-fetch", `"tailnetId":"root","spaceId":"root","signingKeys":true`, false, false},
	} {
		r := map[string]any{"v": membership.ProtocolVersion, "op": tc.op, "requestId": "r", "params": json.RawMessage("{" + tc.params + "}")}
		if tc.remote {
			r["v"], r["sender"] = membership.PeerVersion, sender
		}
		if _, err := membership.Parse(mustJSON(t, r), tc.remote); (err == nil) != tc.ok {
			t.Errorf("%s remote=%t %s: %v", tc.op, tc.remote, tc.params, err)
		}
	}
}

func TestRebuiltNetworkShowsNoKeyOfAnotherMember(t *testing.T) {
	bob, mallory := fixedIdentity("bob", "b", 21), fixedIdentity("mallory", "b", 51)
	old := signingKey("b", 2, 2)
	for name, next := range map[string]testIdentity{"another account": mallory, "same device": bob} {
		for _, restarts := range []string{"", "forgotten", "forgotten rebuilt"} {
			t.Run(name+"/"+restarts, func(t *testing.T) {
				n := settled(t)
				n.hand(old)
				n.refresh("b", 1)
				n.expectKeys("a", old)
				n.run("a", "tailnet-shutdown", membership.ShutdownParams{OperationID: "close", TailnetID: "root",
					ExpectedRevision: n.status("a").Revision, Confirmed: true, Reason: "test"})
				n.run("a", "tailnet-forget", membership.ForgetParams{OperationID: "forget", TailnetID: "root"})
				if strings.Contains(restarts, "forgotten") {
					n.reopen("a")
				}
				n.create(n.ids["a"])
				n.nodes["b"].Close()
				n.paths["b"] = ""
				n.join("a", next, next.owner+"-sub", false)
				if strings.Contains(restarts, "rebuilt") {
					n.reopen("a")
				}
				uids := map[string]string{"a": "u.alice-sub", "b": "u." + next.owner + "-sub"}
				n.seats("a", uids)
				if next.owner == "bob" {
					n.expectKeys("a", old)
					return
				}
				n.expectKeys("a")
				if code := n.submit("a", old); code != "" {
					t.Fatalf("a record of a former member still blocks its key: %s", code)
				}
				n.reopen("a")
				n.seats("a", uids)
				n.expectKeys("a", old)
			})
		}
	}
}

func TestLateRefusalDoesNotOutliveTheNetwork(t *testing.T) {
	for _, rebuiltFirst := range []bool{false, true} {
		n := settled(t)
		n.held, n.release = make(chan struct{}), make(chan struct{})
		n.old["a"] = true
		done := make(chan struct{})
		go func() { defer close(done); _, _ = n.call("b", "dm-roster", keyedRead) }()
		<-n.held
		n.mu.Lock()
		n.old["a"], n.held = false, nil
		n.mu.Unlock()
		answer := func() { n.release <- struct{}{}; <-done }
		n.run("b", "tailnet-forget", membership.ForgetParams{OperationID: "forget", TailnetID: "root", Left: true})
		if !rebuiltFirst {
			answer()
		}
		n.run("b", "membership-init", membership.InitParams{OperationID: "again", TailnetID: "root", Authority: n.ids["a"].authority(7448),
			Members: []membership.Member{}, Migration: membership.Migration{Source: "new", Completed: true}})
		n.refresh("b", 1)
		if rebuiltFirst {
			n.expectKeys("b")
			answer()
		}
		if _, err := n.call("b", "dm-roster", keyedRead); err != nil {
			t.Errorf("rebuilt first %t: %v", rebuiltFirst, err)
		}
	}
}

func TestLateRosterKeepsTheRepairOfTheRebuiltNetwork(t *testing.T) {
	for _, rebuiltFirst := range []bool{false, true} {
		n := settled(t)
		n.held, n.release = make(chan struct{}), make(chan struct{})
		done := make(chan struct{})
		go func() {
			defer close(done)
			if _, err := n.call("b", "dm-roster", keyedRead); err != nil {
				t.Errorf("late roster: %v", err)
			}
		}()
		<-n.held
		n.mu.Lock()
		n.held = nil
		n.mu.Unlock()
		answer := func() { n.release <- struct{}{}; <-done }
		if !rebuiltFirst {
			answer()
		}
		n.run("b", "tailnet-forget", membership.ForgetParams{OperationID: "forget", TailnetID: "root", Left: true})
		n.run("b", "membership-init", membership.InitParams{OperationID: "again", TailnetID: "root", Authority: n.ids["a"].authority(7448),
			Members: []membership.Member{}, Migration: membership.Migration{Source: "new", Completed: true}})
		n.refresh("b", 1)
		fetched := n.count("b>a roster-fetch")
		n.background("b")
		n.wait("b>a roster-fetch", fetched+1)
		time.Sleep(200 * time.Millisecond)
		key := signingKey("b", 2, 2)
		n.hand(key)
		n.wait("b>a member-signing-key", 1)
		n.until("b", key)
		if rebuiltFirst {
			answer()
		}
		time.Sleep(1500 * time.Millisecond)
		if got := n.count("b>a member-signing-key"); got != 1 {
			t.Errorf("rebuilt first %t: a late roster caused %d extra submissions", rebuiltFirst, got-1)
		}
		if code := n.submit("a", signingKey("b", 2, 3)); code != "" {
			t.Fatal(code)
		}
		n.until("b", key)
		if n.count("b>a roster-fetch") != fetched+1 {
			t.Fatal("the test must stay within one refresh")
		}
	}
}

func TestSigningRevisionNamesItsSpace(t *testing.T) {
	n := pair(t)
	n.admit("a", n.ids["b"], "child", "bob-sub", false)
	for _, device := range []string{"b", "a", "b", "a"} {
		n.refresh(device, 1)
	}
	n.hand(signingKey("a", 1, 1))
	n.refresh("a", 1)
	n.hand(signingKey("b", 2, 2))
	n.refresh("b", 1)
	for space, want := range map[string]string{"root": rootSigningRevision, "child": childSigningRevision} {
		var out rosterView
		data := n.run("a", "dm-roster", map[string]any{"tailnetId": "root", "spaceId": space, "signingKeys": true})
		if err := json.Unmarshal(data, &out); err != nil || len(*out.SigningKeys) != 2 || *out.SigningRevision != want {
			t.Errorf("%s: %s", space, data)
		}
	}
}

func TestKeyFieldsComeTogether(t *testing.T) {
	n := pair(t)
	keyed := string(n.run("a", "dm-roster", keyedRead))
	add := func(fields string) string { return strings.TrimSuffix(rosterBefore, "}") + fields + "}" }
	for _, good := range []string{rosterBefore, keyed} {
		if err := membership.ValidateResult("dm-roster", []byte(good)); err != nil {
			t.Fatal(err)
		}
	}
	for _, bad := range []string{add(`,"signingKeys":null`), add(`,"signingRevision":""`), add(`,"signingRevision":"","signingKeys":null`), add(`,"signingKeys":[]`),
		add(`,"signingRevision":"","signingKeys":[]`), strings.Replace(keyed, `"signingKeys":[]`, `"signingKeys":null`, 1)} {
		if membership.ValidateResult("dm-roster", []byte(bad)) == nil {
			t.Errorf("accepted %s", bad[len(bad)-60:])
		}
	}
}

func TestAmbiguousKeyFileIsDamaged(t *testing.T) {
	n := pair(t)
	for _, content := range []string{`{"schemaVersion":1,"tailnets":{"root":null}}`, `{"schemaVersion":2,"schemaVersion":1,"tailnets":{}}`, `{"schemaVersion":1,"tailnets":null}`} {
		n.nodes["a"].Close()
		if err := os.WriteFile(n.paths["a"]+".signing-keys", []byte(content), 0600); err != nil {
			t.Fatal(err)
		}
		if n.open(n.ids["a"]).SigningKeyFileError() == nil {
			t.Errorf("accepted %s", content)
		}
	}
}
