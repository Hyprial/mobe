// With the switch off, a device that used the notice before behaves as if it never had.
package addresstest

import (
	"slices"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/addressbook"
)

func TestTheSwitchOffIsTheSidecarOfToday(t *testing.T) {
	n, d := network(t, "a", "b")
	a, b := d[0], d[1]
	recorded := a.address
	before := n.invite(a, "same")
	n.move(a, 2)
	n.eventually("b learns", n.knows(b, a))
	n.eventually("confirmed", n.settled(a))
	for _, m := range d {
		n.down(m)
	}
	t.Setenv(addressbook.Switch, "")
	files := map[*device]string{}
	for _, m := range d {
		files[m] = n.bytes(m, ".addresses")
		n.open(m)
	}
	since := n.mark()
	if err := n.fetch(b); membership.Code(err) != "AUTHORITY_UNREACHABLE" {
		t.Fatalf("b used a learned address: %v", err)
	}
	if got := n.attempts(b, since); !slices.Equal(got, []attempt{{"b", recorded, "", false}}) {
		t.Fatalf("other dials than today: %d", len(got))
	}
	if again := n.invite(a, "same"); string(again) != string(before) {
		t.Fatal("an invitation has other bytes")
	}
	if i := n.read(n.invite(a, "later")); i.Authority.Address != recorded {
		t.Fatal("an invitation names the new address")
	}
	fresh := n.device("fresh")
	n.open(fresh)
	n.join(fresh, a.pin())
	if err := n.redeem(fresh, n.invite(a, "same")); membership.Code(err) != "AUTHORITY_PIN_MISMATCH" {
		t.Fatalf("an invitation with another address: %v", err)
	}
	for _, m := range d {
		if n.bytes(m, ".addresses") != files[m] {
			t.Fatal("the file changed")
		}
	}
}
