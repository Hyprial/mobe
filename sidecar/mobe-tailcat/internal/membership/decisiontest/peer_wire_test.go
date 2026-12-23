package decisiontest

import (
	"bufio"
	"bytes"
	"encoding/base64"
	"errors"
	"io"
	"net"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/redeemproof"
)

var wirePurposes = map[bool]string{false: "master", true: "device"}

type wireSession struct {
	conn net.Conn
	r    *bufio.Reader
	done chan struct{}
}

func openWire(t *testing.T, f *peerFixture) *wireSession {
	t.Helper()
	client, server := net.Pipe()
	dl := time.Now().Add(3 * time.Second)
	if client.SetDeadline(dl) != nil || server.SetDeadline(dl) != nil {
		t.Fatal("set pipe deadline failed")
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		f.store.ServeRedemption(server, f.peer, f.server, f.derive)
	}()
	t.Cleanup(func() {
		_ = client.Close()
		_ = server.Close()
		select {
		case <-done:
		case <-time.After(time.Second):
			t.Error("authority did not exit after pipe cleanup")
		}
	})
	return &wireSession{conn: client, r: bufio.NewReader(client), done: done}
}

func (s *wireSession) send(t *testing.T, v any) {
	t.Helper()
	if _, err := s.conn.Write(append(mustJSONBytes(t, v), '\n')); err != nil {
		t.Fatal("write wire frame failed")
	}
}

func (s *wireSession) sendProof(t *testing.T, reqID string, mac [32]byte) {
	t.Helper()
	s.send(t, map[string]any{"v": membership.PeerVersion, "op": "invite-proof", "requestId": reqID, "mac": base64.RawURLEncoding.EncodeToString(mac[:])})
}

func (s *wireSession) readResponse(t *testing.T) membership.Response {
	t.Helper()
	line, err := s.r.ReadBytes('\n')
	if err != nil {
		t.Fatal("read wire frame failed")
	}
	var resp membership.Response
	if err := membership.DecodeFields(bytes.TrimSuffix(line, []byte{'\n'}), &resp); err != nil {
		t.Fatalf("decode response failed: %s", membership.Code(err))
	}
	return resp
}

func (s *wireSession) waitClosed(t *testing.T, abort bool) {
	t.Helper()
	if abort {
		_ = s.conn.Close()
	} else if _, err := s.r.Read(make([]byte, 1)); !errors.Is(err, io.EOF) {
		t.Fatalf("expected closed connection, got eof=%v", errors.Is(err, io.EOF))
	}
	select {
	case <-s.done:
	case <-time.After(time.Second):
		t.Fatal("ServeRedemption did not exit")
	}
}

func beginWireRedeem(t *testing.T, f *peerFixture, bound bool) (*wireSession, redeemproof.Context) {
	t.Helper()
	s := openWire(t, f)
	s.send(t, f.request)
	resp := s.readResponse(t)
	var ch struct {
		ProofKey   string `json:"proofKey"`
		SpaceID    string `json:"spaceId"`
		Generation string `json:"generation"`
		Nonce      string `json:"nonce"`
	}
	var p membership.RedeemParams
	if resp.V != membership.PeerVersion || resp.Event != "invite-challenge" || resp.RequestID != f.request.RequestID ||
		resp.Op != "invite-redeem" || membership.DecodeFields(resp.Data, &ch) != nil || membership.DecodeFields(f.request.Params, &p) != nil {
		t.Fatalf("unexpected challenge: v=%d event=%q op=%q code=%q", resp.V, resp.Event, resp.Op, resp.Code)
	}
	var nonce [32]byte
	if len(ch.Nonce) != base64.RawURLEncoding.EncodedLen(len(nonce)) {
		t.Fatalf("unexpected nonce length: %d", len(ch.Nonce))
	}
	n, err := base64.RawURLEncoding.Strict().Decode(nonce[:], []byte(ch.Nonce))
	if ch.ProofKey != wirePurposes[bound] || ch.SpaceID != f.invite.TailnetID || ch.Generation != "issue" || err != nil || n != len(nonce) || nonce == ([32]byte{}) {
		t.Fatalf("invalid challenge fields: proofKey=%q gen=%q", ch.ProofKey, ch.Generation)
	}
	return s, redeemproof.Context{
		Peer: f.peer, AuthorityID: f.invite.Authority.DeviceID, AuthorityServer: f.invite.Authority.ServerPublic,
		TailnetID: f.invite.TailnetID, SpaceID: ch.SpaceID, InviteID: f.invite.InviteID,
		Generation: ch.Generation, MasterPublic: f.sender.MasterPublic, OperationID: p.OperationID, Challenge: nonce,
	}
}

func wireProve(t *testing.T, f *peerFixture, bound bool, c redeemproof.Context) [32]byte {
	t.Helper()
	if !bound {
		mac, err := redeemproof.Prove(f.master, c)
		if err != nil {
			t.Fatal("master proof failed")
		}
		return mac
	}
	derived, err := keys.DeriveClientPrivate(f.master, f.server.Public())
	if err != nil {
		t.Fatal("derive client private failed")
	}
	c.MasterPublic = ""
	mac, err := redeemproof.ProveDevice(derived, c)
	if err != nil {
		t.Fatal("device proof failed")
	}
	return mac
}

func assertWireDecision(t *testing.T, f *peerFixture, wantState string, consumed bool) {
	t.Helper()
	_, out := mustStoreDecisions(t, f.store, f.invite.TailnetID, f.invite.Token)
	if len(out.Decisions) != 1 {
		t.Fatalf("decisions len=%d, want 1", len(out.Decisions))
	}
	d := out.Decisions[0]
	ok := d.InviteID == f.invite.InviteID && d.Generation == "issue" && d.SpaceID == f.invite.TailnetID && d.State == wantState
	if consumed {
		ok = ok && d.Owner == f.sender.Owner && d.DeviceID == f.sender.DeviceID &&
			d.Peer == f.peer && d.MasterPublic == f.sender.MasterPublic && d.ServerPublic == f.sender.ServerPublic
	} else {
		ok = ok && d.Owner == "" && d.DeviceID == "" && d.Peer == "" && d.MasterPublic == "" && d.ServerPublic == ""
	}
	if !ok {
		t.Fatalf("unexpected decision: state=%q consumed=%v hasDevice=%v", d.State, consumed, d.DeviceID != "")
	}
}

func assertWireRefusal(t *testing.T, s *wireSession, f *peerFixture, req membership.Request, wantCode, wantState string) {
	t.Helper()
	resp := s.readResponse(t)
	if resp.V != membership.PeerVersion || resp.Event != "error" || resp.Code != wantCode ||
		resp.RequestID != req.RequestID || resp.Op != req.Op || len(resp.Data) != 0 {
		t.Fatalf("unexpected error: v=%d event=%q op=%q code=%q hasData=%v", resp.V, resp.Event, resp.Op, resp.Code, len(resp.Data) != 0)
	}
	s.waitClosed(t, false)
	assertWireDecision(t, f, wantState, false)
}

func TestPeerV2WireValidBothPurposes(t *testing.T) {
	for _, bound := range []bool{false, true} {
		t.Run(wirePurposes[bound], func(t *testing.T) {
			f := newPeerFixture(t, bound)
			s, c := beginWireRedeem(t, f, bound)
			s.sendProof(t, f.request.RequestID, wireProve(t, f, bound, c))
			final := s.readResponse(t)
			var roster membership.Roster
			if final.V != membership.PeerVersion || final.Event != "membership-result" || final.RequestID != f.request.RequestID ||
				final.Op != "invite-redeem" || membership.ValidateResult("invite-redeem", final.Data) != nil || membership.DecodeFields(final.Data, &roster) != nil {
				t.Fatalf("unexpected result: v=%d event=%q op=%q code=%q", final.V, final.Event, final.Op, final.Code)
			}
			found := false
			for _, m := range roster.Members {
				if m.DeviceID == f.sender.DeviceID && m.State == "active" && m.Owner == f.sender.Owner &&
					m.MasterPublic == f.sender.MasterPublic && m.ServerPublic == f.sender.ServerPublic &&
					m.ClientPublicByServer[f.invite.Authority.ServerPublic] == f.peer {
					found = true
				}
			}
			if roster.TailnetID != f.invite.TailnetID || roster.DeviceID != f.sender.DeviceID || roster.Authority != f.invite.Authority || !found {
				t.Fatalf("unexpected roster: rev=%d members=%d found=%v", roster.Revision, len(roster.Members), found)
			}
			s.waitClosed(t, false)
			assertWireDecision(t, f, membership.InviteStateRedeemed, true)
		})
	}
}

func TestPeerV2WireProofMismatchRefused(t *testing.T) {
	mismatches := map[string]func(*redeemproof.Context){
		"tailnet":          func(c *redeemproof.Context) { c.TailnetID += "-wrong" },
		"scope":            func(c *redeemproof.Context) { c.SpaceID += "-wrong" },
		"generation":       func(c *redeemproof.Context) { c.Generation += "-wrong" },
		"invite":           func(c *redeemproof.Context) { c.InviteID += "-wrong" },
		"authority":        func(c *redeemproof.Context) { c.AuthorityID += "-wrong" },
		"authority-server": func(c *redeemproof.Context) { c.AuthorityServer = newNodeKey() },
		"operation":        func(c *redeemproof.Context) { c.OperationID += "-wrong" },
		"challenge":        func(c *redeemproof.Context) { c.Challenge[0] = 1 + (c.Challenge[0] & 1) },
	}
	for _, bound := range []bool{false, true} {
		t.Run(wirePurposes[bound], func(t *testing.T) {
			for name, alter := range mismatches {
				t.Run(name, func(t *testing.T) {
					f := newPeerFixture(t, bound)
					s, c := beginWireRedeem(t, f, bound)
					alter(&c)
					s.sendProof(t, f.request.RequestID, wireProve(t, f, bound, c))
					assertWireRefusal(t, s, f, f.request, "INVITE_INVALID", membership.InviteStateIssued)
				})
			}
			t.Run("purpose", func(t *testing.T) {
				f := newPeerFixture(t, bound)
				s, c := beginWireRedeem(t, f, bound)
				s.sendProof(t, f.request.RequestID, wireProve(t, f, !bound, c))
				assertWireRefusal(t, s, f, f.request, "INVITE_INVALID", membership.InviteStateIssued)
			})
		})
	}
}

func TestPeerV2WireVersionReplayAndMidWithdraw(t *testing.T) {
	for _, bound := range []bool{false, true} {
		t.Run(wirePurposes[bound], func(t *testing.T) {
			t.Run("old-version-1", func(t *testing.T) {
				f := newPeerFixture(t, bound)
				req := f.request
				req.V = 1
				s := openWire(t, f)
				s.send(t, req)
				assertWireRefusal(t, s, f, req, "PEER_UPGRADE_REQUIRED", membership.InviteStateIssued)
			})
			t.Run("replay-old-mac", func(t *testing.T) {
				f := newPeerFixture(t, bound)
				s1, c1 := beginWireRedeem(t, f, bound)
				oldMAC := wireProve(t, f, bound, c1)
				s1.waitClosed(t, true)
				assertWireDecision(t, f, membership.InviteStateIssued, false)
				s2, c2 := beginWireRedeem(t, f, bound)
				if c2.Challenge == c1.Challenge {
					t.Fatal("fresh challenge reused prior nonce")
				}
				s2.sendProof(t, f.request.RequestID, oldMAC)
				assertWireRefusal(t, s2, f, f.request, "INVITE_INVALID", membership.InviteStateIssued)
			})
			t.Run("withdraw-before-proof", func(t *testing.T) {
				f := newPeerFixture(t, bound)
				s, c := beginWireRedeem(t, f, bound)
				var wd membership.WithdrawResult
				wdErr := make(chan error, 1)
				go func() {
					var err error
					wd, err = f.store.Withdraw(membership.WithdrawParams{OperationID: "withdraw-mid", TailnetID: f.invite.TailnetID, InviteID: f.invite.InviteID, Generation: "issue"})
					wdErr <- err
				}()
				select {
				case err := <-wdErr:
					if err != nil || !wd.Withdrawn || wd.Consumed || wd.State != membership.InviteStateWithdrawn || wd.DeviceID != "" {
						t.Fatalf("mid-flight withdraw failed: code=%s state=%q consumed=%v", membership.Code(err), wd.State, wd.Consumed)
					}
				case <-time.After(time.Second):
					t.Fatal("withdraw blocked while authority awaited proof")
				}
				s.sendProof(t, f.request.RequestID, wireProve(t, f, bound, c))
				code := "INVITE_INVALID"
				if bound {
					code = "INVITE_WITHDRAWN"
				}
				assertWireRefusal(t, s, f, f.request, code, membership.InviteStateWithdrawn)
			})
		})
	}
}
