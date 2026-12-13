package boundtest

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
)

func TestV7IssuerWithdraw(t *testing.T) {
	issuer, guest := newIdentity(t, "issuer", "a"), newIdentity(t, "guest", "b")
	m, path, auth := openAuthority(t, issuer, "root")
	peer, err := guest.derive(auth.ServerPublic)
	if err != nil {
		t.Fatal(err)
	}
	execute := func(op string, params any, want string) json.RawMessage {
		t.Helper()
		data, err := m.Execute(t.Context(), membership.Request{V: 7, Op: op, RequestID: "req", Params: mustJSON(t, params)})
		if (want == "" && err != nil) || (want != "" && membership.Code(err) != want) {
			t.Fatalf("%s: got %v, want %q", op, err, want)
		}
		return data
	}
	issue := func(op string, bound bool) membership.InviteV3 {
		t.Helper()
		p := membership.CreateParams{TailnetID: "root", SpaceID: "root", OperationID: op, ExpiresAtMs: time.Now().Add(time.Minute).UnixMilli()}
		if bound {
			p.BoundOwner, p.BoundSubject, p.BoundClientPublic = guest.owner, "uid", peer
		}
		var result struct {
			Invite membership.InviteV3 `json:"invite"`
		}
		if json.Unmarshal(execute("invite-create", p, ""), &result) != nil || result.Invite.InviteID == "" {
			t.Fatal("missing issued invite")
		}
		return result.Invite
	}
	free, bound, usable := issue("free", false), issue("bound", true), issue("usable", false)
	var calls atomic.Int32
	admit := func(context.Context, membership.MemberAdmitParams) error { calls.Add(1); return nil }
	m.SetMemberAdmitProvider(admit)
	for generation, inv := range map[string]membership.InviteV3{"free": free, "bound": bound} {
		p := membership.WithdrawParams{OperationID: "cancel-" + generation, TailnetID: "root", InviteID: inv.InviteID, Generation: "usable"}
		execute("invite-withdraw", p, "INVITE_GENERATION_MISMATCH")
		p.Generation = generation
		data := execute("invite-withdraw", p, "")
		var out membership.WithdrawResult
		if membership.ValidateResult("invite-withdraw", data) != nil || json.Unmarshal(data, &out) != nil || !out.Withdrawn || out.Consumed || out.Generation != generation || out.InviteID != inv.InviteID || out.SpaceID != "root" || out.TailnetID != "root" || bytes.Contains(data, []byte(inv.Token)) {
			t.Fatal("wrong withdrawal result")
		}
		check := func() {
			t.Helper()
			resp := sendRedeem(t, m, guest, peer, "use-"+generation, inv)
			if resp.Event != "error" || resp.Code != "INVITE_INVALID" || calls.Load() != 0 {
				t.Fatalf("withdrawn redemption: event=%s code=%s calls=%d", resp.Event, resp.Code, calls.Load())
			}
		}
		check()
		m.Close()
		m, err = membership.Open(path, issuer.sender(), issuer.derive, nil)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(m.Close)
		m.SetMemberAdmitProvider(admit)
		before, err := os.ReadFile(path)
		if err != nil || !bytes.Equal(execute("invite-withdraw", p, ""), data) {
			t.Fatal("withdrawal retry after reopen")
		}
		check()
		after, err := os.ReadFile(path)
		if err != nil || !bytes.Equal(before, after) {
			t.Fatal("withdrawal retry or refused redemption rewrote store")
		}
	}
	p := membership.WithdrawParams{OperationID: "late", TailnetID: "root", InviteID: usable.InviteID, Generation: "usable"}
	m.SetMemberAdmitProvider(func(context.Context, membership.MemberAdmitParams) error {
		return &membership.Error{Value: "AUTHORITY_UNREACHABLE"}
	})
	if resp := sendRedeem(t, m, guest, peer, "use", usable); resp.Code != "AUTHORITY_UNREACHABLE" {
		t.Fatalf("claim: %s", resp.Code)
	}
	execute("invite-withdraw", p, "INVITE_CONSUMED")
	m.SetMemberAdmitProvider(admit)
	if resp := sendRedeem(t, m, guest, peer, "use", usable); resp.Event != "membership-result" || calls.Load() != 1 {
		t.Fatalf("unrelated invite: %s", resp.Code)
	}
	execute("invite-withdraw", p, "INVITE_CONSUMED")
}
