// The notice is about members in use. Joining is not part of it: with the switch on, a
// managing device that moved issues the invitations of today, and they work as today.
package addresstest

import (
	"strings"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/addressbook"
)

func TestTheSwitchDoesNotChangeInvitationsAndJoining(t *testing.T) {
	answers := map[string][]string{}
	for _, state := range []string{"", "1"} {
		t.Setenv(addressbook.Switch, state)
		n, d := network(t, "a", "b")
		a := d[0]
		recorded := a.address
		before := n.invite(a, "same")
		n.move(a, 2)
		if state == "1" {
			n.eventually("b learns", n.knows(d[1], a))
		}
		if again := n.invite(a, "same"); string(again) != string(before) {
			t.Fatal("an invitation has other bytes")
		}
		later := n.invite(a, "later")
		if n.read(later).Authority.Address != recorded {
			t.Fatal("an invitation names the new address")
		}
		marked := []byte(strings.Replace(string(later), "{", `{"addressChanged":true,`, 1))
		waiting, other := n.device("waiting"), n.device("other")
		n.open(waiting)
		n.join(waiting, n.read(before).Authority)
		n.open(other)
		n.join(other, a.pin())
		since := n.mark()
		got := []string{membership.Code(n.redeem(waiting, before)), membership.Code(n.redeem(waiting, marked)), membership.Code(n.redeem(other, later))}
		tried := n.attempts(waiting, since)
		if len(tried) != 1 || tried[0] != (attempt{"waiting", recorded, "", false}) || len(n.attempts(other, since)) != 0 {
			t.Fatalf("other dials than today: %d", len(tried))
		}
		answers[state] = got
		for i, want := range []string{"AUTHORITY_UNREACHABLE", "BAD_REQUEST", "AUTHORITY_PIN_MISMATCH"} {
			if got[i] != want {
				t.Fatalf("switch %q, case %d: %s", state, i, got[i])
			}
		}
	}
	if strings.Join(answers[""], " ") != strings.Join(answers["1"], " ") {
		t.Fatal("the switch changes how joining is refused")
	}
}
