// Invitations after a move: what they look like, who can use them, and what stays on disk.
package addresstest

import (
	"encoding/json"
	"strings"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/addressbook"
)

var digest = strings.Repeat("ab", 32)

func (n *mesh) confirm(manager, d *device, operation string, invite json.RawMessage) error {
	n.t.Helper()
	n.must(manager, "invite-project-v1", membership.ProjectionParams{OperationID: "project-" + operation, TailnetID: org, SpaceID: org,
		InviteID: n.read(invite).InviteID, Generation: operation, Name: "Studio", ACL: "acl", Digest: digest})
	data, err := n.call(d, "invite-preview-v1", map[string]any{"invite": invite, "inviteDigest": digest})
	if err != nil {
		return err
	}
	var preview membership.PreviewResult
	if err := json.Unmarshal(data, &preview); err != nil {
		n.t.Fatal(err)
	}
	_, err = n.call(d, "invite-confirm-v1", map[string]any{"invite": invite, "inviteDigest": digest, "operationId": "confirm-" + d.id, "proof": preview.Proof})
	return err
}

func TestAnInvitationIsMarkedOnlyAfterAMove(t *testing.T) {
	t.Parallel()
	n, d := network(t, "a", "b")
	a := d[0]
	recorded := a.address
	before := n.invite(a, "one")
	if strings.Contains(string(before), "addressChanged") || n.read(before).Authority.Address != recorded {
		t.Fatal("an invitation is marked without a move")
	}
	n.move(a, 2)
	after := n.invite(a, "two")
	if !strings.Contains(string(after), `"addressChanged":true`) || n.read(after).Authority.Address != a.address {
		t.Fatal("an invitation after a move does not say so")
	}
	if strings.Contains(n.bytes(a, ""), "addressChanged") || n.recorded(a) != recorded {
		t.Fatal("the membership store took the new address")
	}
	n.move(a, 1)
	if strings.Contains(string(n.invite(a, "three")), "addressChanged") {
		t.Fatal("an invitation is marked although the recorded address is right")
	}
}

func TestANewMemberUsesAnInvitationIssuedAfterAMove(t *testing.T) {
	t.Parallel()
	n, d := network(t, "a", "b")
	a := d[0]
	recorded := a.address
	n.move(a, 2)
	redeemed, confirmed := n.device("r"), n.device("s")
	for _, x := range []struct {
		d    *device
		with func(json.RawMessage) error
	}{
		{redeemed, func(i json.RawMessage) error { return n.redeem(redeemed, i) }},
		{confirmed, func(i json.RawMessage) error { return n.confirm(a, confirmed, "two", i) }},
	} {
		operation := "one"
		if x.d == confirmed {
			operation = "two"
		}
		invite := n.invite(a, operation)
		n.open(x.d)
		n.join(x.d, n.read(invite).Authority)
		if err := x.with(invite); err != nil {
			t.Fatalf("%s: %v", x.d.id, err)
		}
		if x.d == redeemed {
			if err := x.with(invite); err != nil {
				t.Fatalf("a repeated redemption: %v", err)
			}
		}
		if err := n.fetch(x.d); err != nil {
			t.Fatal(err)
		}
		if n.recorded(x.d) != a.address {
			t.Fatal("the new member recorded another address than its invitation")
		}
	}
	if n.recorded(a) != recorded || strings.Contains(n.bytes(a, ""), "addressChanged") {
		t.Fatal("the invitation changed the membership store")
	}
	n.down(a)
	n.up(a)
}

func TestAnUnfinishedJoinContinuesWithANewInvitation(t *testing.T) {
	t.Parallel()
	for _, way := range []string{"redeem", "confirm"} {
		t.Run(way, func(t *testing.T) {
			t.Parallel()
			n, d := network(t, "a", "b")
			a := d[0]
			dead := n.invite(a, "one")
			late := n.device("late")
			n.open(late)
			n.join(late, n.read(dead).Authority)
			n.move(a, 2)
			if err := n.redeem(late, dead); membership.Code(err) != "AUTHORITY_UNREACHABLE" {
				t.Fatalf("the old invitation: %v", err)
			}
			invite := n.invite(a, "two")
			var err error
			if way == "redeem" {
				err = n.redeem(late, invite)
			} else {
				err = n.confirm(a, late, "two", invite)
			}
			if err != nil {
				t.Fatal(err)
			}
			if n.recorded(late) != n.read(dead).Authority.Address {
				t.Fatal("the invitation replaced the recorded address")
			}
			n.run(late)
			n.eventually("the new member hears of the address", n.knows(late, a))
			if err := n.fetch(late); err != nil {
				t.Fatal(err)
			}
		})
	}
}

func TestAnInvitationOfAnotherDeviceIsRefused(t *testing.T) {
	t.Parallel()
	n, d := network(t, "a", "b")
	a := d[0]
	n.move(a, 2)
	invite := n.read(n.invite(a, "one"))
	joiner, other := n.device("j"), n.device("other")
	n.open(joiner)
	n.join(joiner, invite.Authority)
	changes := map[string]func(*membership.Authority){
		"device":     func(p *membership.Authority) { p.DeviceID = "z" },
		"owner":      func(p *membership.Authority) { p.Owner = "z" },
		"master key": func(p *membership.Authority) { p.MasterPublic = other.sender().MasterPublic },
		"server key": func(p *membership.Authority) { p.ServerPublic, p.Address = other.serverPublic(), other.address },
		"port":       func(p *membership.Authority) { p.ControlPort++ },
	}
	for what, change := range changes {
		forged := invite
		change(&forged.Authority)
		data, _ := json.Marshal(forged)
		since := n.mark()
		if err := n.redeem(joiner, data); membership.Code(err) != "AUTHORITY_PIN_MISMATCH" {
			t.Fatalf("%s: %v", what, err)
		}
		if len(n.attempts(joiner, since)) != 0 {
			t.Fatalf("%s: the device was called", what)
		}
	}
}

func TestTheSwitchOffRefusesAMarkedInvitation(t *testing.T) {
	n, d := network(t, "a", "b")
	a := d[0]
	recorded := a.address
	n.move(a, 2)
	flagged := n.invite(a, "flagged")
	joined := n.device("j")
	n.open(joined)
	n.join(joined, n.read(flagged).Authority)
	if err := n.redeem(joined, flagged); err != nil {
		t.Fatal(err)
	}
	for _, m := range n.devices {
		n.down(m)
	}
	t.Setenv(addressbook.Switch, "")
	for _, m := range n.devices {
		n.open(m)
	}
	if i := n.invite(a, "later"); strings.Contains(string(i), "addressChanged") || n.read(i).Authority.Address != recorded {
		t.Fatal("an invitation names the new address")
	}
	fresh := n.device("fresh")
	n.open(fresh)
	n.join(fresh, a.pin())
	since := n.mark()
	if err := n.redeem(fresh, flagged); membership.Code(err) != "BAD_REQUEST" {
		t.Fatalf("a marked invitation: %v", err)
	}
	if len(n.attempts(fresh, since)) != 0 {
		t.Fatal("a marked invitation led to a dial")
	}
	if err := n.fetch(joined); membership.Code(err) != "AUTHORITY_PIN_MISMATCH" {
		t.Fatalf("a roster with another address: %v", err)
	}
}
