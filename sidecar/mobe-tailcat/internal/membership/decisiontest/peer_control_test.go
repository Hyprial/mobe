package decisiontest

import (
	"bytes"
	"context"
	"encoding/json"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/tailscale/tailcat"
	"tailscale.com/types/key"
)

type peerFixture struct {
	store     *membership.DecisionStore
	path      string
	authority membership.Sender
	server    key.NodePrivate
	derive    membership.Derive
	master    key.NodePrivate
	sender    membership.Sender
	peer      string
	invite    membership.InviteV3
	request   membership.Request
}

func deriveFor(master key.NodePrivate) membership.Derive {
	return func(server string) (string, error) {
		var pub key.NodePublic
		if err := pub.UnmarshalText([]byte(server)); err != nil {
			return "", err
		}
		derived, err := keys.DeriveClientPrivate(master, pub)
		if err != nil {
			return "", err
		}
		return derived.Public().String(), nil
	}
}

func (f *peerFixture) setClient(t *testing.T, owner string) {
	t.Helper()
	f.master = key.NewNode()
	srv := key.NewNode().Public()
	info := tailcat.ConnInfo{ServerPublic: tailcat.NodePublic{NodePublic: srv}, RegionID: 1}
	f.sender = membership.Sender{Owner: owner, DeviceID: owner + "-dev", MasterPublic: f.master.Public().String(), ServerPublic: srv.String(), Address: string(info.Addr())}
	var err error
	f.peer, err = deriveFor(f.master)(f.authority.ServerPublic)
	if err != nil {
		t.Fatal("derive peer")
	}
}

func (f *peerFixture) redeem(t *testing.T, op string) membership.Request {
	t.Helper()
	p := membership.RedeemParams{OperationID: op, Invite: f.invite, ClientPublicByServer: map[string]string{f.authority.ServerPublic: f.peer}}
	return membership.Request{V: membership.PeerVersion, Op: "invite-redeem", RequestID: "req-" + op, Params: mustJSONBytes(t, p), Sender: &f.sender}
}

func (f *peerFixture) issue(t *testing.T, scope, generation string, bound bool) {
	t.Helper()
	p := membership.CreateParams{OperationID: generation, TailnetID: "root", SpaceID: scope, ExpiresAtMs: time.Now().Add(15 * time.Minute).UnixMilli()}
	if bound {
		p.BoundOwner, p.BoundSubject, p.BoundClientPublic = f.sender.Owner, "uid123", f.peer
	}
	inv, err := f.store.Create(p)
	if err != nil {
		t.Fatalf("issue: %s", membership.Code(err))
	}
	f.invite = inv
	f.request = f.redeem(t, "use-"+generation)
}

func newPeerFixture(t *testing.T, bound bool) *peerFixture {
	t.Helper()
	server, master := key.NewNode(), key.NewNode()
	path, self := seedAuthorityKeys(t, "root", server, master)
	f := &peerFixture{store: openDecisionStore(t, path, self), path: path, authority: self, server: server, derive: deriveFor(master)}
	f.setClient(t, "bob")
	f.issue(t, "root", "issue", bound)
	return f
}

func (f *peerFixture) client(t *testing.T, dial membership.Dial) *membership.Manager {
	t.Helper()
	if dial == nil {
		dial = func(context.Context, membership.Authority) (net.Conn, error) {
			a, b := net.Pipe()
			go f.store.ServeRedemption(b, f.peer, f.server, f.derive)
			return a, nil
		}
	}
	m, err := membership.Open(filepath.Join(t.TempDir(), "client", "store"), f.sender, deriveFor(f.master), dial)
	if err != nil {
		t.Fatalf("client: %s", membership.Code(err))
	}
	t.Cleanup(m.Close)
	m.SetRedemptionKeys(f.master, key.NodePrivate{})
	return m
}

func (f *peerFixture) exchange(t *testing.T) json.RawMessage {
	t.Helper()
	data, err := f.client(t, nil).ExchangeRedemption(t.Context(), f.invite.Authority, f.request)
	if err != nil {
		t.Fatalf("exchange: %s", membership.Code(err))
	}
	return data
}

func TestPeerRestartReplayAndScope(t *testing.T) {
	for _, bound := range []bool{false, true} {
		f := newPeerFixture(t, bound)
		rootInvite, rootRequest := f.invite.InviteID, f.request
		first := f.exchange(t)
		var roster membership.Roster
		if membership.DecodeFields(first, &roster) != nil || len(roster.Members) != 2 || roster.DeviceID != f.sender.DeviceID || roster.Revision != 2 {
			t.Fatal("wrong redemption roster")
		}
		original := readFileBytes(t, f.path)
		f.store.Close()
		f.store = openDecisionStore(t, f.path, f.authority)
		f.request.RequestID = "after-restart"
		if !bytes.Equal(first, f.exchange(t)) {
			t.Fatal("different receipt after restart")
		}
		m := f.client(t, nil)
		_, err := m.ExchangeRedemption(t.Context(), f.invite.Authority, f.redeem(t, "second"))
		requireCode(t, err, "INVITE_CONSUMED")
		if !bytes.Equal(original, readFileBytes(t, f.path)) {
			t.Fatal("replay or refusal changed file")
		}
		f.issue(t, "child", "attach", bound)
		if membership.DecodeFields(f.exchange(t), &roster) != nil || roster.Revision != 2 || len(roster.Members) != 2 {
			t.Fatal("child redemption changed root roster")
		}
		f.issue(t, "child", "duplicate", bound)
		_, err = m.ExchangeRedemption(t.Context(), f.invite.Authority, f.request)
		requireCode(t, err, "MEMBER_CONFLICT")
		_, err = f.store.Withdraw(membership.WithdrawParams{OperationID: "close-root", TailnetID: "root", InviteID: rootInvite, Generation: "issue"})
		if err != nil {
			t.Fatal("withdraw consumed root")
		}
		f.store.Close()
		f.store = openDecisionStore(t, f.path, f.authority)
		_, err = m.ExchangeRedemption(t.Context(), f.invite.Authority, rootRequest)
		requireCode(t, err, "INVITE_INVALID")
		_, page := mustStoreDecisions(t, f.store, "root")
		states := map[string]string{}
		for _, d := range page.Decisions {
			states[d.Generation] = d.State
		}
		if states["issue"] != "withdrawn" || states["attach"] != "redeemed" || states["duplicate"] != "issued" {
			t.Fatal("scope states after reopen")
		}
	}
}

func TestPeerLostResponseAndReceiptIntegrity(t *testing.T) {
	f := newPeerFixture(t, true)
	s, c := beginWireRedeem(t, f, true)
	s.sendProof(t, f.request.RequestID, wireProve(t, f, true, c))
	s.waitClosed(t, true)
	f.store.Close()
	var root map[string]any
	if json.Unmarshal(readFileBytes(t, f.path), &root) != nil {
		t.Fatal("decode committed store")
	}
	receipt := mapAt(t, root, "operations", "use-issue")
	good := mustJSONBytes(t, root)
	result := mapAt(t, receipt, "result")
	result["deviceId"] = "different"
	requireInvalidStore(t, f.path, f.authority, mustJSONBytes(t, root))
	result["deviceId"] = f.sender.DeviceID
	mapAt(t, receipt, "request", "params", "clientPublicByServer")[f.authority.ServerPublic] = newNodeKey()
	requireInvalidStore(t, f.path, f.authority, mustJSONBytes(t, root))
	writePrivate(t, f.path, good)
	f.store = openDecisionStore(t, f.path, f.authority)
	var replay membership.Roster
	if membership.DecodeFields(f.exchange(t), &replay) != nil || replay.Revision != 2 || !bytes.Equal(readFileBytes(t, f.path), good) {
		t.Fatal("lost reply did not replay the original commit")
	}
}

func TestPeerTransportIdentityAndFailedDerivation(t *testing.T) {
	f := newPeerFixture(t, false)
	before := readFileBytes(t, f.path)
	if _, err := membership.Parse(mustJSONBytes(t, f.request), true); err != nil {
		t.Fatal("serving v8 parser refused v2 request")
	}
	wrongPeer := *f
	wrongPeer.peer = newNodeKey()
	_, err := wrongPeer.client(t, nil).ExchangeRedemption(t.Context(), f.invite.Authority, f.request)
	requireCode(t, err, "MEMBER_CONFLICT")
	failed := *f
	failed.derive = func(string) (string, error) { return "", &membership.Error{Value: "INTERNAL"} }
	_, err = failed.client(t, nil).ExchangeRedemption(t.Context(), f.invite.Authority, f.request)
	requireCode(t, err, "INTERNAL")
	if !bytes.Equal(before, readFileBytes(t, f.path)) {
		t.Fatal("failed redemption changed durable state")
	}
	f.exchange(t)
}

func TestPeerConcurrentSingleConsumer(t *testing.T) {
	f := newPeerFixture(t, false)
	g := *f
	g.setClient(t, "charlie")
	g.request = g.redeem(t, "other")
	type outcome struct {
		peer string
		err  error
	}
	done := make(chan outcome, 2)
	start := make(chan struct{})
	for _, who := range []*peerFixture{f, &g} {
		client := who.client(t, nil)
		go func() {
			<-start
			_, err := client.ExchangeRedemption(t.Context(), who.invite.Authority, who.request)
			done <- outcome{who.peer, err}
		}()
	}
	close(start)
	a, b := <-done, <-done
	if a.err != nil {
		a, b = b, a
	}
	if a.err != nil {
		t.Fatal("no redemption succeeded")
	}
	requireCode(t, b.err, "INVITE_CONSUMED")
	f.store.Close()
	f.store = openDecisionStore(t, f.path, f.authority)
	_, page := mustStoreDecisions(t, f.store, "root", f.invite.Token)
	if len(page.Decisions) != 1 || page.Decisions[0].Peer != a.peer || page.Decisions[0].State != "redeemed" {
		t.Fatal("incorrect durable winner")
	}
}

func TestPeerBindingAndOperationConflict(t *testing.T) {
	f := newPeerFixture(t, true)
	saved := readFileBytes(t, f.path)
	g := *f
	g.setClient(t, "bob")
	g.request = g.redeem(t, "other")
	_, err := g.client(t, nil).ExchangeRedemption(t.Context(), g.invite.Authority, g.request)
	requireCode(t, err, "INVITE_INVALID")
	_, err = f.client(t, nil).ExchangeRedemption(t.Context(), f.invite.Authority, f.redeem(t, "issue"))
	requireCode(t, err, "OPERATION_CONFLICT")
	if !bytes.Equal(saved, readFileBytes(t, f.path)) {
		t.Fatal("refusal changed store")
	}
	f.exchange(t)
}

func TestPeerClientChecksPinBeforeDial(t *testing.T) {
	f := newPeerFixture(t, false)
	m := f.client(t, func(context.Context, membership.Authority) (net.Conn, error) {
		t.Fatal("dialed a different authority")
		return nil, nil
	})
	pin := f.invite.Authority
	pin.DeviceID = "other"
	_, err := m.ExchangeRedemption(t.Context(), pin, f.request)
	requireCode(t, err, "AUTHORITY_PIN_MISMATCH")
}

func TestPeerClientRejectsOldVersionOrMissingChallenge(t *testing.T) {
	for _, version := range []int{1, 2} {
		f := newPeerFixture(t, false)
		m := f.client(t, func(context.Context, membership.Authority) (net.Conn, error) {
			a, b := net.Pipe()
			go func() {
				defer b.Close()
				var r membership.Request
				if json.NewDecoder(b).Decode(&r) != nil {
					return
				}
				json.NewEncoder(b).Encode(membership.Response{V: version, Op: r.Op, RequestID: r.RequestID, Event: "membership-result", Data: json.RawMessage(`{}`)})
			}()
			return a, nil
		})
		_, err := m.ExchangeRedemption(t.Context(), f.invite.Authority, f.request)
		if version == 1 {
			requireCode(t, err, "PEER_UPGRADE_REQUIRED")
		} else {
			requireCode(t, err, "BAD_REQUEST")
		}
	}
}
func TestInvitePreviewV1(t *testing.T) {
	f := newPeerFixture(t, false)
	digest := "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
	project := map[string]any{"operationId": "publish", "tailnetId": "root", "spaceId": "root", "inviteId": f.invite.InviteID, "generation": "issue", "name": "Studio", "aclSpaceId": "acl", "inviteDigest": digest, "expectedRevision": 0}
	request := func(op string, p any) membership.Request {
		return membership.Request{V: 8, RequestID: "req", Op: op, Params: mustJSONBytes(t, p)}
	}
	if _, err := os.Stat(f.path); err != nil {
		t.Fatal("store missing")
	}
	local := request("invite-project-v1", project)
	if _, err := membership.Parse(mustJSONBytes(t, local), false); err != nil {
		t.Fatal("projection unsupported")
	}
	f.store.Close()
	a, err := membership.Open(f.path, f.authority, f.derive, nil)
	if err != nil {
		t.Fatal("open authority")
	}
	defer a.Close()
	a.SetRedemptionKeys(key.NodePrivate{}, f.server)
	client := f.client(t, func(context.Context, membership.Authority) (net.Conn, error) {
		l, r := net.Pipe()
		go a.ServeControl(r, f.peer)
		return l, nil
	})
	execute := func(m *membership.Manager, r membership.Request) json.RawMessage {
		data, e := m.Execute(t.Context(), r)
		if e != nil {
			t.Fatalf("%s: %s", r.Op, membership.Code(e))
		}
		return data
	}
	receipt := execute(a, local)
	if !bytes.Equal(execute(a, local), receipt) {
		t.Fatal("projection replay changed")
	}
	before, err := os.ReadFile(f.path)
	if err != nil {
		t.Fatal("read authority")
	}
	params := map[string]any{"invite": f.invite, "inviteDigest": digest}
	preview := func() membership.PreviewResult {
		var out membership.PreviewResult
		if membership.DecodeFields(execute(client, request("invite-preview-v1", params)), &out) != nil || out.Name != "Studio" || out.SpaceID != "root" || out.ExpiresAtMs != f.invite.ExpiresAtMs || out.Proof == "" {
			t.Fatal("bad preview")
		}
		return out
	}
	first, second := preview(), preview()
	if first.Proof == second.Proof {
		t.Fatal("same proof")
	}
	wrong := map[string]any{"invite": f.invite, "inviteDigest": digest[1:] + "0"}
	if _, err := client.Execute(t.Context(), request("invite-preview-v1", wrong)); err == nil {
		t.Fatal("wrong digest accepted")
	}
	after, err := os.ReadFile(f.path)
	if err != nil || !bytes.Equal(before, after) {
		t.Fatal("preview wrote authority state")
	}
	invalidate := map[string]any{"operationId": "invalidate", "tailnetId": "root", "spaceId": "root", "inviteId": f.invite.InviteID, "generation": "issue", "expectedRevision": 1}
	execute(a, request("invite-invalidate-v1", invalidate))
	project["operationId"] = "republish"
	project["expectedRevision"] = 2
	execute(a, request("invite-project-v1", project))
	confirm := func(p membership.PreviewResult) membership.Request {
		return request("invite-confirm-v1", map[string]any{"invite": f.invite, "inviteDigest": digest, "operationId": "consume", "proof": p.Proof})
	}
	if _, err := client.Execute(t.Context(), confirm(first)); err == nil {
		t.Fatal("stale revision accepted")
	}
	current := preview()
	execute(client, confirm(current))
	if _, err := client.Execute(t.Context(), confirm(current)); err == nil {
		t.Fatal("duplicate consume")
	}
	a.Close()
	f.store = openDecisionStore(t, f.path, f.authority)
	data, err := f.store.Decisions("root", "")
	var result membership.InviteDecisionsResult
	if err != nil || membership.DecodeFields(data, &result) != nil || len(result.Decisions) != 1 {
		t.Fatal("decision missing")
	}
	d := result.Decisions[0]
	if d.Confirmed == nil || d.Confirmed.Revision != 3 || d.Confirmed.Digest != digest || d.DeviceID != f.sender.DeviceID || d.State != "redeemed" {
		t.Fatal("confirmation not durable")
	}
}
func TestProjectionUpgradeAndWithdrawal(t *testing.T) {
	f := newPeerFixture(t, false)
	digest := "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
	params := map[string]any{"operationId": "publish", "tailnetId": "root", "spaceId": "root", "inviteId": f.invite.InviteID, "generation": "issue", "name": "Studio", "aclSpaceId": "acl", "inviteDigest": digest, "expectedRevision": 0}
	publish := membership.Request{V: 8, RequestID: "request", Op: "invite-project-v1", Params: mustJSONBytes(t, params)}
	request := membership.Request{V: 8, RequestID: "request", Op: "invite-preview-v1", Params: mustJSONBytes(t, map[string]any{"invite": f.invite, "inviteDigest": digest})}
	client := f.client(t, nil)
	_, err := client.Execute(t.Context(), request)
	requireCode(t, err, "SERVICE_UNAVAILABLE")
	if _, err = f.store.Project(publish); err != nil {
		t.Fatal("publish")
	}
	f.store.Close()
	f.store = openDecisionStore(t, f.path, f.authority)
	if _, err = f.store.Project(publish); err != nil {
		t.Fatal("receipt")
	}
	_, err = client.Execute(t.Context(), request)
	requireCode(t, err, "SERVICE_UNAVAILABLE")
	if _, err = f.store.Withdraw(membership.WithdrawParams{OperationID: "withdraw", TailnetID: "root", InviteID: f.invite.InviteID, Generation: "issue"}); err != nil {
		t.Fatal("withdraw")
	}
	_, err = client.Execute(t.Context(), request)
	requireCode(t, err, "INVITE_INVALID")
}

func TestProjectionFrames(t *testing.T) {
	var corpus struct{ Frames []json.RawMessage }
	data, err := os.ReadFile("../../../../../contract/sidecar-tailcat/invite-preview-v1.json")
	if err != nil || json.Unmarshal(data, &corpus) != nil || len(corpus.Frames) != 2 {
		t.Fatal("missing projection frames")
	}
	for _, frame := range corpus.Frames {
		if _, err := membership.Parse(frame, false); err != nil {
			t.Fatal("frame rejected")
		}
		if _, err := membership.Parse(frame, true); err == nil {
			t.Fatal("remote projection accepted")
		}
	}
}

func TestPreviewConcurrentConsumers(t *testing.T) {
	for _, competitor := range []string{"redeem", "withdraw", "confirm"} {
		t.Run(competitor, func(t *testing.T) {
			f := newPeerFixture(t, false)
			digest := "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
			request := func(op string, p any) membership.Request {
				return membership.Request{V: 8, RequestID: "req", Op: op, Params: mustJSONBytes(t, p)}
			}
			f.store.Close()
			authority, err := membership.Open(f.path, f.authority, f.derive, nil)
			if err != nil {
				t.Fatal("open authority")
			}
			defer authority.Close()
			authority.SetRedemptionKeys(key.NodePrivate{}, f.server)
			dial := func(context.Context, membership.Authority) (net.Conn, error) {
				l, r := net.Pipe()
				go authority.ServeControl(r, f.peer)
				return l, nil
			}
			_, err = authority.Project(request("invite-project-v1", map[string]any{
				"operationId": "publish", "tailnetId": "root", "spaceId": "root", "inviteId": f.invite.InviteID, "generation": "issue",
				"name": "Studio", "aclSpaceId": "acl", "inviteDigest": digest, "expectedRevision": 0,
			}))
			if err != nil {
				t.Fatal("projection failed")
			}
			one, two := f.client(t, dial), f.client(t, dial)
			result, err := one.Execute(t.Context(), request("invite-preview-v1", map[string]any{"invite": f.invite, "inviteDigest": digest}))
			var out membership.PreviewResult
			if err != nil || membership.DecodeFields(result, &out) != nil {
				t.Fatal("check failed")
			}
			confirm := func(id string) membership.Request {
				return request("invite-confirm-v1", map[string]any{"invite": f.invite, "inviteDigest": digest, "operationId": id, "proof": out.Proof})
			}
			first, other := confirm("primary"), confirm("secondary")
			start := make(chan struct{})
			done := make(chan error, 1)
			go func() {
				<-start
				_, e := one.Execute(t.Context(), first)
				done <- e
			}()
			close(start)
			switch competitor {
			case "redeem":
				_, err = two.ExchangeRedemption(t.Context(), f.invite.Authority, f.request)
			case "withdraw":
				_, err = authority.Withdraw(membership.WithdrawParams{OperationID: "withdraw", TailnetID: "root", InviteID: f.invite.InviteID, Generation: "issue"})
			default:
				_, err = two.Execute(t.Context(), other)
			}
			confirmed := <-done == nil
			data, e := authority.Decisions("root", "")
			var rows membership.InviteDecisionsResult
			if e != nil || membership.DecodeFields(data, &rows) != nil || len(rows.Decisions) != 1 {
				t.Fatal("missing decision")
			}
			row := rows.Decisions[0]
			if (competitor == "redeem" && (row.Confirmed != nil) != confirmed) || (competitor == "confirm" && row.Confirmed == nil) {
				t.Fatal("confirmation receipt mismatch")
			}
			if competitor == "withdraw" {
				if err != nil || row.State != "withdrawn" || (row.Confirmed != nil) != (row.DeviceID != "") || (confirmed && row.Confirmed == nil) || row.Active == nil || *row.Active {
					t.Fatal("revocation did not fence consumption")
				}
			} else if (err == nil) == confirmed || row.State != "redeemed" {
				t.Fatal("expected exactly one consumer")
			}
		})
	}
}
