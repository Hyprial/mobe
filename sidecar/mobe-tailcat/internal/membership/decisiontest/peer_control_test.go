package decisiontest

import (
	"bytes"
	"context"
	"encoding/json"
	"net"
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
	if _, err := membership.Parse(mustJSONBytes(t, f.request), true); membership.Code(err) != "PEER_UPGRADE_REQUIRED" {
		t.Fatal("serving v7 parser accepted v2 request")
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
