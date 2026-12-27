// The way of an address from the device that moved to the devices that have to know it.
package addresstest

import (
	"bytes"
	"encoding/json"
	"os"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
)

func TestMembersLearnANewAddressOfTheManagingDevice(t *testing.T) {
	t.Parallel()
	n, d := network(t, "a", "b", "c")
	a, b, c := d[0], d[1], d[2]
	recorded := a.address
	n.move(a, 2)
	for _, m := range []*device{b, c} {
		n.eventually(m.id+" learns the address", n.knows(m, a))
		if err := n.fetch(m); err != nil {
			t.Fatal(err)
		}
		if strings.Contains(n.bytes(m, ".addresses"), "null") {
			t.Fatal("an empty list became null")
		}
	}
	n.eventually("all confirmed", n.settled(a))
	for _, m := range d {
		if n.recorded(m) != recorded {
			t.Fatalf("%s changed the recorded address", m.id)
		}
	}
	since := n.mark()
	n.down(b)
	n.up(b)
	n.eventually("b connects after a restart", func() bool { return n.fetch(b) == nil })
	if first := n.toward(b, a, since)[0]; first.address != a.address || !first.reached {
		t.Fatal("a restart lost the learned address")
	}
}

func TestAnAddressTravelsBetweenMembersAndToTheManagingDevice(t *testing.T) {
	t.Parallel()
	n, d := network(t, "a", "b", "c")
	n.move(d[1], 2)
	n.eventually("a learns", n.knows(d[0], d[1]))
	n.eventually("c learns", n.knows(d[2], d[1]))
	n.eventually("all confirmed", n.settled(d[1]))
}

func TestAMemberThatWasOfflineLearnsTheAddressLater(t *testing.T) {
	t.Parallel()
	n, d := network(t, "a", "b", "c")
	a, b := d[0], d[1]
	n.down(b)
	n.move(a, 2)
	n.eventually("only b is left", func() bool { return slices.Equal(n.file(a).Pending, []string{b.serverPublic()}) })
	n.down(a)
	n.up(a)
	if !slices.Equal(n.file(a).Pending, []string{b.serverPublic()}) {
		t.Fatal("a restart lost the open notice")
	}
	n.up(b)
	n.eventually("b learns", n.knows(b, a))
	n.eventually("b connects", func() bool { return n.fetch(b) == nil })
	n.eventually("all confirmed", n.settled(a))
}

func TestANoticeWithoutConfirmationIsSentAgain(t *testing.T) {
	t.Parallel()
	n, d := network(t, "a", "b")
	a, b := d[0], d[1]
	cut := 0
	n.set(func() {
		n.saved = func(from *device, line []byte) bool {
			if cut == 0 && bytes.Contains(line, []byte(`"event":"address-saved"`)) {
				cut++
				return false
			}
			return true
		}
	})
	n.move(a, 2)
	n.eventually("b learns", n.knows(b, a))
	number := n.learned(b, a).Number
	if slices.Equal(n.file(a).Pending, []string{}) {
		t.Fatal("the notice went away without a confirmation")
	}
	n.eventually("confirmed at the second try", n.settled(a))
	if n.learned(b, a).Number != number {
		t.Fatal("the repeated notice has another number")
	}
}

func TestAReturnToTheRecordedAddressIsAChange(t *testing.T) {
	t.Parallel()
	n, d := network(t, "a", "b")
	a, b := d[0], d[1]
	recorded := a.address
	n.move(a, 2)
	n.eventually("b learns the second address", n.knows(b, a))
	n.eventually("confirmed", n.settled(a))
	before := n.learned(b, a).Number
	n.move(a, 1)
	if a.address != recorded {
		t.Fatal("the test did not return to the first address")
	}
	n.eventually("b learns the first address again", n.knows(b, a))
	if n.learned(b, a).Number <= before {
		t.Fatal("the number did not grow")
	}
	since := n.mark()
	if err := n.fetch(b); err != nil {
		t.Fatal(err)
	}
	if got := n.toward(b, a, since); got[0].address != recorded || !got[0].reached {
		t.Fatal("b still tries the address in between first")
	}
}

func TestAMemberAwayDuringTwoMovesLearnsTheLastAddress(t *testing.T) {
	t.Parallel()
	n, d := network(t, "a", "b")
	a, b := d[0], d[1]
	n.down(b)
	n.move(a, 2)
	between := a.address
	n.move(a, 3)
	n.up(b)
	n.eventually("b learns", n.knows(b, a))
	n.eventually("b connects", func() bool { return n.fetch(b) == nil })
	if slices.ContainsFunc(n.attempts(b, 0), func(x attempt) bool { return x.address == between }) {
		t.Fatal("b heard of the address in between")
	}
}

func TestADeviceThatMovedBeforeTheFileExistedTellsEverybody(t *testing.T) {
	t.Parallel()
	n, d := network(t, "a", "b")
	a, b := d[0], d[1]
	n.down(a)
	n.forgetFile(a)
	n.set(func() { a.address = a.at(2) })
	n.up(a)
	n.eventually("b learns", n.knows(b, a))
	n.eventually("confirmed", n.settled(a))
	n.down(a)
	n.forgetFile(a)
	number := n.learned(b, a).Number
	n.set(func() { a.address = a.at(3) })
	n.up(a)
	n.eventually("b learns although the number was lost", n.knows(b, a))
	if n.learned(b, a).Number <= number {
		t.Fatal("the number did not grow")
	}
}

func TestAPeerThatDoesNotKnowTheNoticeStaysOpen(t *testing.T) {
	t.Parallel()
	n, d := network(t, "a", "b")
	a, b := d[0], d[1]
	n.set(func() { b.old = true })
	n.move(a, 2)
	n.eventually("a asked b", func() bool { return n.asked(a, b) == 1 })
	if !slices.Equal(n.file(a).Pending, []string{b.serverPublic()}) {
		t.Fatal("a peer without the notice counts as told")
	}
	if len(n.file(b).Learned) != 0 {
		t.Fatal("b learned something")
	}
}

func TestSeveralManagingDevices(t *testing.T) {
	t.Parallel()
	n, d := network(t, "a", "b", "c")
	a, b, c := d[0], d[1], d[2]
	set := membership.AuthoritySetParams{TailnetID: org, DeviceIDs: []string{"a", "b"}}
	for _, m := range d {
		n.eventually(m.id+" has two managing devices", func() bool { _, err := n.call(m, "authority-set", set); return err == nil })
	}
	n.move(b, 2)
	n.eventually("c learns about b", n.knows(c, b))
	n.eventually("a learns about b", n.knows(a, b))
	n.down(a)
	since := n.mark()
	n.eventually("c reaches b at the new address", func() bool {
		_ = n.fetch(c)
		return slices.ContainsFunc(n.toward(c, b, since), func(x attempt) bool { return x.address == b.address && x.op == "roster-fetch" })
	})
}

func TestAManagingDeviceThatMovedMayRecordItsEarlierAddress(t *testing.T) {
	t.Parallel()
	n := newMesh(t)
	a, b, c := n.device("a"), n.device("b"), n.device("c")
	all := []*device{a, b, c}
	roster := membership.Roster{TailnetID: org, Authority: a.pin(), Revision: 2, LeaseSeconds: 300}
	for _, d := range all {
		row := d.member()
		row.Revision = 2
		for _, server := range all {
			row.ClientPublicByServer[server.serverPublic()] = d.keyTo(server)
		}
		roster.Members = append(roster.Members, row)
	}
	for _, d := range []*device{b, c} {
		n.open(d)
		n.join(d, a.pin())
		if err := d.m.ApplyRoster(roster, time.Now()); err != nil {
			t.Fatal(err)
		}
		n.must(d, "authority-set", membership.AuthoritySetParams{TailnetID: org, DeviceIDs: []string{"a", "b"}})
	}
	earlier := b.address
	n.down(b)
	n.set(func() { b.address = b.at(2) })
	n.open(b)
	roster.Revision, roster.Members = 3, slices.Clone(roster.Members)
	roster.Members[1].Address, roster.Members[1].Revision = b.address, 3
	for _, d := range []*device{b, c} {
		if err := d.m.ApplyRoster(roster, time.Now()); err != nil {
			t.Fatal(err)
		}
	}
	if err := n.fetch(c); err != nil {
		t.Fatal(err)
	}
	if n.recorded(b) != earlier || n.recorded(c) != b.address {
		t.Fatal("a recorded address was taken from the answer")
	}
	n.must(c, "authority-set", membership.AuthoritySetParams{TailnetID: org, DeviceIDs: []string{"b"}})
	if err := n.fetch(c); err != nil {
		t.Fatalf("only one managing device: %v", err)
	}
	if n.recorded(b) != earlier || n.recorded(c) != b.address {
		t.Fatal("a recorded address was taken from the answer of the only managing device")
	}
}

func TestNobodyIsToldBeforeTheChangeIsStored(t *testing.T) {
	t.Parallel()
	n, d := network(t, "a", "b")
	a, b := d[0], d[1]
	n.eventually("all confirmed", n.settled(a))
	n.down(a)
	n.forgetFile(a)
	if err := os.Mkdir(a.path+".addresses", 0o700); err != nil {
		t.Fatal(err)
	}
	n.set(func() { a.address = a.at(2) })
	since := n.mark()
	n.up(a)
	time.Sleep(4 * time.Second)
	if slices.ContainsFunc(n.attempts(a, since), func(x attempt) bool { return x.op == "address-notice" }) || n.knows(b, a)() {
		t.Fatal("told before it was stored")
	}
	n.forgetFile(a)
	n.eventually("b learns", n.knows(b, a))
	if n.file(a).Own.Address != a.address {
		t.Fatal("the change is not stored")
	}
}

func TestAFileThatCannotBeReadForAWhileIsKept(t *testing.T) {
	t.Parallel()
	n, d := network(t, "a", "b")
	a, b := d[0], d[1]
	n.move(a, 2)
	n.eventually("b learns", n.knows(b, a))
	n.eventually("confirmed", n.settled(a))
	before := n.learned(b, a)
	n.down(b)
	path := b.path + ".addresses"
	if err := os.Rename(path, path+".kept"); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(path, path); err != nil {
		t.Fatal(err)
	}
	n.set(func() {
		n.route = func(from *device, pin membership.Authority) *device {
			if from == b && pin.Address == a.at(3) {
				return a
			}
			return nil
		}
	})
	n.up(b)
	if event, _ := n.tell(b, claim{device: "a", address: a.at(3), number: before.Number + 1, as: a, keys: a}); event != "error" {
		t.Errorf("a notice was taken: %s", event)
	}
	time.Sleep(3 * time.Second)
	if info, err := os.Lstat(path); err != nil || info.Mode()&os.ModeSymlink == 0 {
		t.Fatalf("the file was replaced: %v", err)
	}
	if err := os.Rename(path+".kept", path); err != nil {
		t.Fatal(err)
	}
	n.eventually("b connects at the learned address", func() bool { return n.fetch(b) == nil })
	if n.learned(b, a) != before {
		t.Fatal("the learned address is another one")
	}
}

func TestAnEntryThatNamesAnotherKeyIsDropped(t *testing.T) {
	t.Parallel()
	n, d := network(t, "a", "b", "c")
	a, b, c := d[0], d[1], d[2]
	n.move(a, 2)
	n.eventually("b learns", n.knows(b, a))
	n.eventually("b is settled", n.settled(b))
	n.down(b)
	f := n.file(b)
	good := f.Learned[a.serverPublic()]
	f.Learned[c.serverPublic()] = entry{a.address, good.Number}
	data, err := json.Marshal(f)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(b.path+".addresses", data, 0o600); err != nil {
		t.Fatal(err)
	}
	n.up(b)
	if n.learned(b, a) != good || n.learned(b, c) != (entry{}) {
		t.Fatalf("after the start: %+v", n.file(b).Learned)
	}
}
