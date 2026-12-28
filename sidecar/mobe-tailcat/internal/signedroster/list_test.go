package signedroster

import (
	"crypto/ed25519"
	"encoding/json"
	"fmt"
	"math/rand/v2"
	"reflect"
	"strings"
	"testing"
)

const testOrg = "group-test"

var trusted = []string{testPublic("owner-1"), testPublic("owner-2")}

func testPeer(device string) Peer {
	digits := strings.Repeat(fmt.Sprintf("%x", len(device)), 63)
	return Peer{Device: device, MasterPublic: "nodekey:" + digits + "e", ServerPublic: "nodekey:" + digits + "f"}
}

func signRow(signer, device, state string, join, n uint64, spaces ...string) Signed {
	if spaces == nil {
		spaces = []string{}
	}
	peer := testPeer(device)
	raw, _ := json.Marshal(map[string]any{
		"v": 1, "org": testOrg, "device": device, "uid": nil, "deviceUid": nil, "signingPublic": nil,
		"masterPublic": peer.MasterPublic, "serverPublic": peer.ServerPublic, "spaces": spaces,
		"state": state, "join": join, "n": n, "signer": testPublic(signer),
	})
	return signRaw(signer, raw)
}

func signRaw(signer string, raw []byte) Signed {
	return Signed{Raw: raw, Signature: ed25519.Sign(testKey(signer), append([]byte("mobe-org-roster-row-v1\x00"), raw...))}
}

func listOf(t *testing.T, rows ...Signed) List {
	t.Helper()
	return merged(t, NewList(testOrg), rows...)
}

func merged(t *testing.T, list List, rows ...Signed) List {
	t.Helper()
	next, refused := list.Merge(rows, trusted)
	if count := countErrors(refused); count != 0 {
		t.Fatalf("%d rows were refused: %v", count, refused)
	}
	return next
}

func countErrors(errs []error) int {
	count := 0
	for _, err := range errs {
		if err != nil {
			count++
		}
	}
	return count
}

func state(list List, device string) string {
	row, _ := list.Row(device)
	return row.Fields().State
}

func wantNumbers(t *testing.T, what string, next func(string) (uint64, uint64, error), device string, join, n uint64) {
	t.Helper()
	gotJoin, gotN, err := next(device)
	if err != nil || gotJoin != join || gotN != n {
		t.Errorf("%s %s: got %d, %d, %v; want %d, %d", what, device, gotJoin, gotN, err, join, n)
	}
}

func TestMergingAnOlderListKeepsTheNewerRows(t *testing.T) {
	older := listOf(t, signRow("owner-1", "a", StateActive, 1, 1), signRow("owner-1", "bb", StateActive, 1, 1))
	member := merged(t, older, signRow("owner-1", "a", StateDeviceRemoved, 1, 5), signRow("owner-1", "bb", StateActive, 1, 7, "s"))
	authority := merged(t, older, member.Rows()...)
	if !reflect.DeepEqual(authority.Rows(), member.Rows()) || !reflect.DeepEqual(merged(t, member, older.Rows()...).Rows(), member.Rows()) {
		t.Error("the two directions differ")
	}
	if state(authority, "a") != StateDeviceRemoved {
		t.Error("the removed device is active")
	}
	if _, _, err := authority.NextChange("a"); err != ErrRemoved {
		t.Errorf("change of a removed device: %v", err)
	}
	wantNumbers(t, "change", authority.NextChange, "bb", 1, 8)
	wantNumbers(t, "join", authority.NextJoin, "a", 2, 6)
}

func TestAdmittingAgainAfterMergingAnOlderListIsActiveEverywhere(t *testing.T) {
	older := listOf(t, signRow("owner-1", "a", StateActive, 1, 1))
	behind := merged(t, older, signRow("owner-1", "a", StateDeviceRemoved, 1, 2))
	member := merged(t, behind, signRow("owner-1", "a", StateActive, 2, 3), signRow("owner-1", "a", StateDeviceRemoved, 2, 4))
	authority := merged(t, older, member.Rows()...)
	join, n, err := authority.NextJoin("a")
	if err != nil {
		t.Fatal(err)
	}
	authority = merged(t, authority, signRow("owner-1", "a", StateActive, join, n))
	for i, replica := range []List{older, behind, member, authority} {
		replica = merged(t, replica, authority.Rows()...)
		if state(replica, "a") != StateActive || !reflect.DeepEqual(replica.Rows(), authority.Rows()) {
			t.Errorf("replica %d is not active", i)
		}
	}
}

func TestNextNumbersFollowTheWinningRow(t *testing.T) {
	list := listOf(t, signRow("owner-1", "a", StateDeviceRemoved, 1, 3), signRow("owner-2", "a", StateActive, 1, 9))
	if state(list, "a") != StateDeviceRemoved {
		t.Error("removed did not win")
	}
	wantNumbers(t, "join", list.NextJoin, "a", 2, 4)
	list = merged(t, list, signRow("owner-1", "a", StateActive, 2, 4))
	wantNumbers(t, "change", list.NextChange, "a", 2, 5)
	wantNumbers(t, "join of an active device", list.NextJoin, "a", 3, 5)
	wantNumbers(t, "change of a new device", list.NextChange, "new", 1, 1)
	wantNumbers(t, "join of a new device", list.NextJoin, "new", 1, 1)
	other, refused := NewList("group-other").Merge([]Signed{signRow("owner-1", "a", StateActive, 1, 9)}, trusted)
	if refused[0] != ErrOrg {
		t.Fatal(refused[0])
	}
	wantNumbers(t, "change after a refused row", other.NextChange, "a", 1, 1)
}

func TestRemovedDevicesCanBeRemovedAgainOrRejoin(t *testing.T) {
	removal := func(list List, state string) func(string) (uint64, uint64, error) {
		return func(device string) (uint64, uint64, error) { return list.NextRemoval(device, state) }
	}
	for _, removed := range []string{StateDeviceRemoved, StateMemberRemoved} {
		list := listOf(t, signRow("owner-1", "a", StateActive, 2, 9), signRow("owner-1", "a", removed, 2, 5))
		if state(list, "a") != removed {
			t.Errorf("%s did not win over a higher n", removed)
		}
		if _, _, err := list.NextChange("a"); err != ErrRemoved {
			t.Errorf("change of %s: %v", removed, err)
		}
		wantNumbers(t, "removal again of "+removed, removal(list, removed), "a", 2, 6)
		wantNumbers(t, "removal of the person after "+removed, removal(list, StateMemberRemoved), "a", 2, 6)
		wantNumbers(t, "join of "+removed, list.NextJoin, "a", 3, 6)
		if again := merged(t, list, signRow("owner-1", "a", StateActive, 3, 6)); state(again, "a") != StateActive {
			t.Errorf("joining after %s gives %s", removed, state(again, "a"))
		}
	}
	person := listOf(t, signRow("owner-1", "a", StateMemberRemoved, 1, 5))
	if _, _, err := person.NextRemoval("a", StateDeviceRemoved); err != ErrRemoved {
		t.Errorf("removal of the device after the person: %v", err)
	}
	active := listOf(t, signRow("owner-1", "a", StateActive, 2, 9))
	wantNumbers(t, "removal of an active device", removal(active, StateDeviceRemoved), "a", 2, 10)
	wantNumbers(t, "removal of a new device", removal(active, StateDeviceRemoved), "new", 1, 1)
}

func TestNextRemovalRefusesOtherStates(t *testing.T) {
	list := listOf(t, signRow("owner-1", "a", StateActive, 1, 1), signRow("owner-1", "bb", StateDeviceRemoved, 1, 1))
	for _, device := range []string{"a", "bb", "new"} {
		for _, state := range []string{StateActive, "removed", ""} {
			if join, n, err := list.NextRemoval(device, state); err != ErrInvalid || join != 0 || n != 0 {
				t.Errorf("%s to %q: got %d, %d, %v", device, state, join, n, err)
			}
		}
	}
}

func TestNumbersThatCannotRiseAreRefused(t *testing.T) {
	list := listOf(t, signRow("owner-1", "a", StateActive, 1, MaxNumber), signRow("owner-1", "bb", StateActive, MaxNumber, 1))
	if _, _, err := list.NextChange("a"); err != ErrExhausted {
		t.Errorf("n: %v", err)
	}
	if _, _, err := list.NextJoin("bb"); err != ErrExhausted {
		t.Errorf("join: %v", err)
	}
}

func TestRowsOfTwoSignersMerge(t *testing.T) {
	first := listOf(t, signRow("owner-1", "a", StateActive, 1, 1), signRow("owner-1", "bb", StateActive, 1, 2))
	second := listOf(t, signRow("owner-2", "bb", StateActive, 1, 3), signRow("owner-2", "ccc", StateActive, 1, 1))
	x, y := merged(t, first, second.Rows()...), merged(t, second, first.Rows()...)
	if !reflect.DeepEqual(x.Rows(), y.Rows()) || len(x.Rows()) != 3 {
		t.Errorf("%d and %d rows", len(x.Rows()), len(y.Rows()))
	}
	if row, _ := x.Row("bb"); row.Fields().Signer != testPublic("owner-2") {
		t.Error("the higher n did not win")
	}
	one, refused := first.Merge(second.Rows(), trusted[:1])
	if refused[0] != ErrSigner || refused[1] != ErrSigner || !reflect.DeepEqual(one.Rows(), first.Rows()) {
		t.Errorf("rows of a signer that is not trusted: %v", refused)
	}
}

func TestTwoSignaturesOfTheSameBytesHaveOneWinner(t *testing.T) {
	a, err := Verify(signRow("owner-1", "a", StateActive, 1, 1), trusted, testOrg)
	if err != nil {
		t.Fatal(err)
	}
	b := Row{fields: a.fields, signed: a.Signed()}
	b.signed.Signature[0]++
	if x, y := compareRows(a, b), compareRows(b, a); x == 0 || x != -y || compareRows(a, a) != 0 {
		t.Errorf("order is %d and %d", x, y)
	}
}

func TestMergeAndReadsDoNotChangeAList(t *testing.T) {
	record := signRow("owner-1", "a", StateActive, 1, 1, "s")
	list := listOf(t, record)
	merged(t, list, signRow("owner-1", "a", StateDeviceRemoved, 1, 5), signRow("owner-1", "bb", StateActive, 1, 1))
	row, _ := list.Row("a")
	record.Raw[0], list.Rows()[0].Raw[0], row.Fields().Spaces[0] = 'x', 'x', "x"
	*row.Fields().MasterPublic = "x"
	if len(list.Rows()) != 1 || list.Rows()[0].Raw[0] != '{' || row.Fields().State != StateActive ||
		row.Fields().Spaces[0] != "s" || *row.Fields().MasterPublic != testPeer("a").MasterPublic {
		t.Error("the list changed")
	}
	wantNumbers(t, "change", list.NextChange, "a", 1, 2)
}

func TestMayCommunicate(t *testing.T) {
	list := listOf(t, signRow("owner-1", "a", StateActive, 1, 1), signRow("owner-1", "bb", StateActive, 1, 1), signRow("owner-1", "ccc", StateDeviceRemoved, 1, 1), signRow("owner-1", "eeeee", StateMemberRemoved, 1, 1))
	otherMaster, otherServer := testPeer("bb"), testPeer("bb")
	otherMaster.MasterPublic, otherServer.ServerPublic = testPeer("a").MasterPublic, testPeer("a").ServerPublic
	for _, item := range []struct {
		name string
		a, b Peer
		want Decision
	}{
		{"both active", testPeer("a"), testPeer("bb"), Allowed},
		{"one removed", testPeer("a"), testPeer("ccc"), DeviceRemoved},
		{"one person removed", testPeer("a"), testPeer("eeeee"), DeviceRemoved},
		{"one not in the list", testPeer("a"), testPeer("dddd"), DeviceUnknown},
		{"another master key", testPeer("a"), otherMaster, KeyMismatch},
		{"another server key", testPeer("a"), otherServer, KeyMismatch},
		{"removed and unknown", testPeer("ccc"), testPeer("dddd"), DeviceRemoved},
		{"unknown and another key", testPeer("dddd"), otherServer, DeviceUnknown},
	} {
		if x, y := list.MayCommunicate(item.a, item.b), list.MayCommunicate(item.b, item.a); x != item.want || y != item.want {
			t.Errorf("%s: got %d and %d, want %d", item.name, x, y, item.want)
		}
	}
}

func TestMemberWithoutAccountAndSpacesMayCommunicate(t *testing.T) {
	file := shared(t)
	list, _ := NewList(file.Org).Merge(file.signed("first", "member-without-account", "removed-without-earlier-row"), file.Trusted)
	peer := func(device string) Peer {
		row, _ := list.Row(device)
		return Peer{Device: device, MasterPublic: *row.Fields().MasterPublic, ServerPublic: *row.Fields().ServerPublic}
	}
	if row, _ := list.Row("phone"); row.Fields().UID != nil || len(row.Fields().Spaces) != 0 {
		t.Fatal("the row has an account or spaces")
	}
	if got := list.MayCommunicate(peer("laptop"), peer("phone")); got != Allowed {
		t.Errorf("member without account: %d", got)
	}
	if got := list.MayCommunicate(peer("laptop"), Peer{Device: "tablet"}); got != DeviceRemoved {
		t.Errorf("removed row without node keys: %d", got)
	}
}

func TestReplicasThatExchangeListsInRandomOrderAgree(t *testing.T) {
	const devices, replicas, valid, invalid = 6, 5, 240, 40
	for seed := range uint64(20) {
		random := rand.New(rand.NewPCG(seed, 2629))
		all := make([]Signed, 0, valid+invalid)
		for range valid {
			device := strings.Repeat("d", 1+random.IntN(devices))
			current := []string{StateActive, StateActive, StateDeviceRemoved, StateMemberRemoved}[random.IntN(4)]
			signer := []string{"owner-1", "owner-2"}[random.IntN(2)]
			all = append(all, signRow(signer, device, current, 1+random.Uint64N(3), 1+random.Uint64N(8), fmt.Sprint(random.IntN(3))))
		}
		for range invalid {
			all = append(all, signRow("outsider", "d", StateActive, 9, 9))
		}
		direct, refused := NewList(testOrg).Merge(all, trusted)
		if count := countErrors(refused); count != invalid || len(direct.Rows()) != devices {
			t.Fatalf("seed %d: %d refused, %d devices", seed, count, len(direct.Rows()))
		}
		random.Shuffle(len(all), func(i, j int) { all[i], all[j] = all[j], all[i] })
		lists := make([]List, replicas)
		for i := range lists {
			lists[i] = NewList(testOrg)
		}
		count := 0
		for _, record := range all {
			to, from := random.IntN(replicas), random.IntN(replicas)
			lists[to], refused = lists[to].Merge([]Signed{record}, trusted)
			count += countErrors(refused)
			lists[to] = merged(t, lists[to], lists[from].Rows()...)
		}
		for range 2 {
			for _, to := range random.Perm(replicas) {
				for _, from := range random.Perm(replicas) {
					lists[to] = merged(t, lists[to], lists[from].Rows()...)
				}
			}
		}
		if count != invalid {
			t.Errorf("seed %d: %d refused, want %d", seed, count, invalid)
		}
		for i, list := range lists {
			if !reflect.DeepEqual(list.Rows(), direct.Rows()) {
				t.Errorf("seed %d: replica %d differs", seed, i)
			}
		}
	}
}

func TestHeldRemovalStaysUntilALaterJoinOrAnotherRemoval(t *testing.T) {
	gone := signRow("owner-2", "laptop", StateDeviceRemoved, 2, 5)
	for name, test := range map[string]struct {
		row  Signed
		held bool
		want string
	}{
		"the same join":                {signRow("owner-1", "laptop", StateActive, 2, 9), true, StateDeviceRemoved},
		"an earlier join":              {signRow("owner-1", "laptop", StateActive, 1, 9), true, StateDeviceRemoved},
		"a later join":                 {signRow("owner-1", "laptop", StateActive, 3, 1), false, StateActive},
		"a removal of this join":       {signRow("owner-1", "laptop", StateDeviceRemoved, 2, 1), false, StateDeviceRemoved},
		"the person is removed":        {signRow("owner-1", "laptop", StateMemberRemoved, 2, 1), false, StateMemberRemoved},
		"a removal of an earlier join": {signRow("owner-1", "laptop", StateDeviceRemoved, 1, 9), true, StateDeviceRemoved},
		"another device is active":     {signRow("owner-1", "tablet", StateActive, 1, 1), true, StateDeviceRemoved},
	} {
		list, err := listOf(t).Hold([]Signed{gone, signRow("owner-2", "phone", StateActive, 1, 1)})
		if err != nil || len(list.Held()) != 1 || len(list.Rows()) != 0 {
			t.Fatalf("held %d, rows %d: %v", len(list.Held()), len(list.Rows()), err)
		}
		list = merged(t, list, test.row)
		if len(list.Held()) == 1 != test.held || state(list, "laptop") != test.want {
			t.Errorf("%s: held %d, state %s", name, len(list.Held()), state(list, "laptop"))
		}
		if !reflect.DeepEqual(list.Rows(), listOf(t, test.row).Rows()) {
			t.Errorf("%s: the shared rows differ", name)
		}
	}
	list, _ := listOf(t).Hold([]Signed{gone})
	for i, step := range []struct {
		row  Signed
		want string
	}{
		{signRow("owner-1", "laptop", StateDeviceRemoved, 1, 9), StateDeviceRemoved},
		{signRow("owner-1", "laptop", StateActive, 2, 1), StateDeviceRemoved},
		{signRow("owner-1", "laptop", StateActive, 3, 1), StateActive},
	} {
		if list = merged(t, list, step.row); state(list, "laptop") != step.want {
			t.Errorf("step %d: state %s, want %s", i, state(list, "laptop"), step.want)
		}
	}
	forged := Signed{Raw: gone.Raw, Signature: make([]byte, 64)}
	if list, err := listOf(t).Hold([]Signed{forged}); err == nil || len(list.Held()) != 0 {
		t.Error("a removal without a valid signature is held")
	}
}
