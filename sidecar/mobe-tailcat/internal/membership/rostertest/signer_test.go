// Where a device takes the signing key from, how it changes, and what a new key does to
// the rows and to the connections that are already proved.
//
// The network is the usual one: device a is the managing device. submit is a put with
// any key; every row of a new key is numbered like the row it replaces, plus one.
// manage sets the managing devices on every device, one after the other. A list file with
// the last possible number can be read but not written again, which blocks the list alone
// and no other file. digestFrom answers for a device with a digest frame that the test wrote.
//
// The last part is about several managing devices whose list also decides who is admitted.
// waiting checks that a managing device whose list is lost refuses the others and says why.
// spread lets b sign a row with second and waits until the given devices have it. The
// removal that a signs and b judges is there for a list without confirmed keys.
// TestRemovalByAnotherManagingDeviceIsRefusedAtOnce waits up to 2m under synctest because
// b and d stop dialing removed c once they hold its removal row, so settled c learns the
// removal on its next 1m periodic exchange interval.
package rostertest

import (
	"crypto/ed25519"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"testing"
	"testing/synctest"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/rosterexchange"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/signedroster"
)

var second, third = newSigner("second"), newSigner("third")

func declare(from, to signer) row {
	raw, _ := json.Marshal(map[string]any{"v": 1, "org": org, "previous": from.public(), "signer": to.public()})
	return row{Raw: raw, Signature: ed25519.Sign(from.private, slices.Concat([]byte("mobe-org-roster-signer-v1\x00"), raw))}
}

func (n *mesh) submit(d *device, by signer, changes []row, rows ...row) error {
	_, err := n.call(d, "signed-roster-put", rosterexchange.PutParams{TailnetID: org, Signer: by.public(), Changes: changes, Rows: append([]row{}, rows...)})
	return err
}

func (n *mesh) believes(d *device, s signer) bool {
	got := n.list(d).Signer
	return got != nil && *got == s.public()
}

func (n *mesh) repin(d, to *device) {
	n.t.Helper()
	var status membership.Status
	if err := json.Unmarshal(n.must(d, "membership-status", map[string]any{"tailnetId": org}), &status); err != nil || len(status.Tailnets) != 1 {
		n.t.Fatalf("status of %s: %v", d.id, err)
	}
	pin := membership.Authority{Owner: "owner-" + to.id, DeviceID: to.id, MasterPublic: to.masterPublic(), ServerPublic: to.serverPublic(), Address: to.address, ControlPort: 7448}
	n.must(d, "authority-repin", membership.RepinParams{OperationID: "repin-" + to.id, TailnetID: org, Authority: pin, ExpectedRevision: status.Tailnets[0].Revision, Confirmed: true})
	if got := n.saved(d); string(got["signer"]) != "null" || string(got["offered"]) != "null" {
		n.t.Fatalf("%s kept a key after the managing device was pinned again", d.id)
	}
}

func (n *mesh) manage(ids ...string) {
	n.t.Helper()
	for _, id := range n.order {
		n.must(n.devices[id], "authority-set", membership.AuthoritySetParams{TailnetID: org, DeviceIDs: ids})
	}
}

func (n *mesh) restart(d *device) {
	n.t.Helper()
	d.stop()
	n.open(d)
}

func (n *mesh) saved(d *device) map[string]json.RawMessage {
	n.t.Helper()
	var doc struct {
		Tailnets map[string]map[string]json.RawMessage
	}
	data, err := os.ReadFile(d.path + ".signed-roster")
	if err != nil || json.Unmarshal(data, &doc) != nil {
		n.t.Fatalf("file of %s: %v", d.id, err)
	}
	return doc.Tailnets[org]
}

func digestFrom(t *testing.T, signer string) func(net.Conn, *device) {
	return func(conn net.Conn, from *device) {
		defer conn.Close()
		c := newTalk(t, conn)
		line, err := c.line()
		var hello frame
		if err != nil || json.Unmarshal([]byte(line), &hello) != nil || hello.Op != "roster-exchange" {
			return
		}
		if c.reply(hello, "roster-challenge", nonce()) != nil {
			return
		}
		if _, err := c.line(); err != nil {
			return
		}
		_ = c.reply(hello, "roster-digest", map[string]any{"digest": strings.Repeat("0", 64), "signer": signer, "changes": []row{}})
	}
}

func TestFirstKeyComesOnlyFromTheManagingDevice(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.put(a, active(a), active(b), active(c))
		n.give(b, active(a), active(b), active(c))
		n.put(c)
		n.set(func() { n.down[[2]string{"a", "c"}] = true })
		for _, d := range []*device{a, b, c} {
			n.run(d)
		}
		time.Sleep(2 * time.Minute)
		if got := n.list(c); got.Signer != nil || len(got.Rows) != 0 {
			t.Errorf("a key without the managing device: %v, %d rows", got.Signer, len(got.Rows))
		}
		if len(n.seen("c", "b", "roster-exchange")) != 0 || len(n.seen("c", "a", "unreached")) == 0 {
			t.Error("without a key only the managing device is dialed")
		}
		if len(n.seen("b", "c", "roster-exchange")) == 0 {
			t.Error("control: another device did reach it")
		}
		n.set(func() { n.down = map[[2]string]bool{} })
		n.reaches("the key", 10*time.Second, func() bool { return n.believes(c, owner) && n.has(c, active(b)) })
	})
}

func TestOnlyTheManagingDeviceOffersAKey(t *testing.T) {
	for _, test := range []struct {
		from    string
		offered bool
	}{{"a", true}, {"b", false}} {
		synctest.Test(t, func(t *testing.T) {
			n, a, b, c := trio(t)
			n.give(c, active(a), active(b), active(c))
			n.set(func() { n.taps[test.from] = digestFrom(t, second.public()) })
			n.run(c)
			time.Sleep(time.Minute)
			got := n.list(c)
			if !n.believes(c, owner) || len(got.Rows) != 3 {
				t.Errorf("%s changed the key", test.from)
			}
			if (got.Offered != nil) != test.offered || test.offered && *got.Offered != second.public() {
				t.Errorf("%s: offered %v", test.from, got.Offered)
			}
		})
	}
}

func TestListThatChangesBetweenPagesIsNotAdopted(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, _, c := trio(t)
		n.put(c)
		asked := 0
		n.set(func() {
			n.taps["a"] = func(conn net.Conn, from *device) {
				defer conn.Close()
				tap := newTalk(t, conn)
				line, err := tap.line()
				var hello frame
				if err != nil || json.Unmarshal([]byte(line), &hello) != nil || hello.Op != "roster-exchange" {
					return
				}
				if tap.reply(hello, "roster-challenge", nonce()) != nil {
					return
				}
				if _, err := tap.line(); err != nil {
					return
				}
				if tap.reply(hello, "roster-digest", map[string]any{"digest": strings.Repeat("0", 64), "signer": owner.public(), "changes": []row{}}) != nil {
					return
				}
				if _, err := tap.line(); err != nil {
					return
				}
				n.set(func() { asked++ })
				_ = tap.reply(hello, "roster-page", map[string]any{"rows": []row{active(a)}, "addresses": map[string]string{}, "next": ""})
			}
		})
		n.run(c)
		time.Sleep(time.Minute)
		n.mu.Lock()
		times := asked
		n.mu.Unlock()
		if times < 2 {
			t.Errorf("control: the rows were asked for %d times", times)
		}
		if got := n.list(c); got.Signer != nil || len(got.Rows) != 0 {
			t.Error("rows that do not match the digest were adopted")
		}
	})
}

func TestNewKeyArrivesThroughAnotherDevice(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.put(a, active(a), active(b), active(c))
		n.put(b)
		n.put(c)
		for _, d := range []*device{a, b, c} {
			n.run(d)
		}
		n.reaches("every pair", 10*time.Second, everyPair([]*device{a, b, c}))
		n.set(func() { n.down[[2]string{"a", "c"}] = true })
		renewed := []row{second.sign(a, "active", 1, 2), second.sign(b, "active", 1, 2), second.sign(c, "active", 1, 2)}
		if err := n.submit(a, second, []row{declare(owner, second)}, renewed...); err != nil {
			t.Fatal(err)
		}
		n.reaches("the new key", 10*time.Second, func() bool {
			return n.believes(b, second) && n.believes(c, second) && n.list(c).Digest == n.list(a).Digest
		})
		for _, d := range []*device{a, b, c} {
			if len(n.closed(d)) != 0 {
				t.Errorf("%s closed connections when the key changed", d.id)
			}
			if older := string(n.saved(d)["older"]); older != "[]" {
				t.Errorf("%s keeps keys that no row needs: %s", d.id, older)
			}
		}
		if !everyPair([]*device{a, b, c})() {
			t.Error("a proved connection was lost")
		}
		for name, test := range map[string]struct {
			row  row
			want bool
		}{"the old key": {owner.sign(b, "active", 1, 9), false}, "the new key": {second.sign(b, "active", 1, 9), true}} {
			talk, line := n.prove(b, c, nil)
			if !strings.Contains(line, "roster-digest") || !strings.Contains(line, `"signer":null`) {
				t.Fatalf("a device that is not the managing one names no key: %s", line)
			}
			talk.send("roster-push", map[string]any{"rows": []row{test.row}, "addresses": map[string]string{}, "next": "", "changes": []row{}})
			talk.read()
			talk.conn.Close()
			if n.has(c, test.row) != test.want {
				t.Errorf("a row of %s: kept %v", name, !test.want)
			}
		}
	})
}

func TestOldKeyStaysOnlyForTheRowsThatNeedIt(t *testing.T) {
	n := newMesh(t)
	a, b := newDevice("a"), newDevice("b")
	n.network(a, b)
	n.put(a, active(a), active(b))
	if err := n.submit(a, second, []row{declare(owner, second)}, second.sign(a, "active", 1, 2)); err != nil {
		t.Fatal(err)
	}
	if older := string(n.saved(a)["older"]); older != `["`+owner.public()+`"]` || !n.has(a, active(b)) {
		t.Errorf("a row of the old key: older %s", older)
	}
	n.restart(a)
	if !n.has(a, active(b)) || !n.believes(a, second) {
		t.Error("a row of the old key was not read back")
	}
	if err := n.submit(a, second, nil, second.sign(b, "active", 1, 2)); err != nil {
		t.Fatal(err)
	}
	if older := string(n.saved(a)["older"]); older != "[]" {
		t.Errorf("no row of the old key is left: older %s", older)
	}
}

func TestPinnedAgainKeepsUnchangedConnections(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		gone := newDevice("gone")
		n.put(a, active(a), active(b), active(c), active(gone))
		n.put(b)
		n.put(c)
		for _, d := range []*device{a, b, c} {
			n.run(d)
		}
		n.reaches("every pair", 10*time.Second, everyPair([]*device{a, b, c}))
		for _, d := range []*device{b, c} {
			d.stop()
		}
		n.repin(a, a)
		n.restart(a)
		if n.list(a).Signer != nil {
			t.Error("after a restart the key is back")
		}
		if !n.has(a, active(gone)) || !a.admits(b) || !a.admits(c) {
			t.Error("the rows or the connections went with the key")
		}
		replaced := third.sign(c, "active", 2, 1)
		if err := n.submit(a, third, nil, third.sign(a, "active", 1, 1), third.sign(b, "active", 1, 1), replaced); err != nil {
			t.Fatal(err)
		}
		if n.has(a, active(gone)) || len(n.list(a).Rows) != 3 {
			t.Error("a row of the earlier key stayed")
		}
		if got := n.closed(a); !slices.Equal(got, []string{c.keyTo(a.serverPublic())}) || !a.admits(b) {
			t.Errorf("a closed %d connections, want only that of the device that joined again", len(got))
		}

		n.open(b)
		n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
		n.run(a)
		n.run(b)
		n.reaches("the other key", 10*time.Second, func() bool { got := n.list(b).Offered; return got != nil && *got == third.public() })
		time.Sleep(time.Minute)
		if !n.believes(b, owner) || !n.has(b, active(gone)) {
			t.Error("a key without a declaration replaced the known one")
		}
		b.stop()
		n.open(b)
		n.repin(b, a)
		n.restart(b)
		if got := n.list(b); got.Signer != nil || len(got.Rows) != 4 {
			t.Error("after a restart the key is back or the rows are gone")
		}
		n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
		n.run(b)
		n.reaches("the key of the pinned device", 10*time.Second, func() bool { return n.believes(b, third) })
		if n.list(b).Digest != n.list(a).Digest {
			t.Error("the key arrived without its rows")
		}
		if got := n.closed(b); !slices.Equal(got, []string{c.keyTo(b.serverPublic())}) || !b.admits(a) {
			t.Errorf("b closed %d connections, want only that of the device that joined again", len(got))
		}
	})
}

func TestPinStaysWhenTheKeyCannotBeCleared(t *testing.T) {
	for _, op := range []string{"authority-repin", "authority-set"} {
		t.Run(op, func(t *testing.T) {
			n := newMesh(t)
			a, b := newDevice("a"), newDevice("b")
			n.network(a, b)
			n.give(b, active(a), active(b))
			kept, err := os.ReadFile(b.lists()[0])
			if err != nil {
				t.Fatal(err)
			}
			last := regexp.MustCompile(`"number":[0-9]+,`).ReplaceAllString(string(kept), fmt.Sprintf(`"number":%d,`, uint64(signedroster.MaxNumber)))
			if last == string(kept) {
				t.Fatal("no obstacle")
			}
			b.stop()
			b.write(t, last)
			n.open(b)
			if !n.believes(b, owner) {
				t.Fatal("control: the list with the last number is read and used")
			}
			pins := func() string {
				data, err := os.ReadFile(b.path)
				if err != nil {
					t.Fatal(err)
				}
				return string(data)
			}
			before := pins()
			var p any = membership.AuthoritySetParams{TailnetID: org, DeviceIDs: []string{"b"}}
			if op == "authority-repin" {
				p = membership.RepinParams{OperationID: "repin", TailnetID: org, ExpectedRevision: 1, Confirmed: true,
					Authority: membership.Authority{Owner: "owner-b", DeviceID: "b", MasterPublic: b.masterPublic(), ServerPublic: b.serverPublic(), Address: b.address, ControlPort: 7448}}
			}
			b.told = nil
			for range 2 {
				if _, err := n.call(b, op, p); membership.Code(err) != "MEMBERSHIP_STORE_INVALID" {
					t.Errorf("the key stayed and the operation reported %v", err)
				}
			}
			if !slices.Equal(b.told, []string{"MEMBERSHIP_STORE_INVALID", "MEMBERSHIP_STORE_INVALID"}) {
				t.Errorf("the engine was told %q", b.told)
			}
			if pins() != before {
				t.Error("the new managing device is stored although the key stayed")
			}
			if backups, _ := filepath.Glob(b.path + ".backup-*"); op == "authority-repin" && len(backups) == 0 {
				t.Error("control: the operation ended before the key had to go")
			}
			b.stop()
			b.write(t, string(kept))
			n.open(b)
			if !n.believes(b, owner) {
				t.Error("control: the earlier managing device and its key still belong together")
			}
			n.must(b, op, p)
			n.restart(b)
			if got := n.list(b); got.Signer != nil || len(got.Rows) != 2 {
				t.Errorf("after a restart: key %v, %d rows", got.Signer, len(got.Rows))
			}
		})
	}
}

func TestSubmittedKeyIsRefusedWhole(t *testing.T) {
	n := newMesh(t)
	a, b := newDevice("a"), newDevice("b")
	n.network(a, b)
	n.put(a, active(a))
	n.put(b)
	broken := declare(owner, second)
	broken.Signature = make([]byte, 64)
	renewed := []row{second.sign(a, "active", 1, 2)}
	params := func(by string, changes []row, rows []row) rosterexchange.PutParams {
		return rosterexchange.PutParams{TailnetID: org, Signer: by, Changes: changes, Rows: rows}
	}
	for name, test := range map[string]struct {
		at     *device
		params rosterexchange.PutParams
		code   string
	}{
		"not the managing device":     {b, params(owner.public(), nil, []row{active(b)}), "AUTHORITY_REQUIRED"},
		"no declaration":              {a, params(second.public(), nil, renewed), "ROSTER_SIGNER_CONFLICT"},
		"declaration of another key":  {a, params(second.public(), []row{declare(third, second)}, renewed), "ROSTER_SIGNER_CONFLICT"},
		"declaration for another key": {a, params(second.public(), []row{declare(owner, third)}, renewed), "ROSTER_SIGNER_CONFLICT"},
		"wrong declaration":           {a, params(second.public(), []row{broken}, renewed), "BAD_REQUEST"},
		"rows without a key":          {a, params("", nil, []row{active(a)}), "BAD_REQUEST"},
		"declaration without a key":   {a, params("", []row{declare(owner, second)}, []row{}), "BAD_REQUEST"},
	} {
		before := n.must(test.at, "signed-roster-get", rosterexchange.GetParams{TailnetID: org})
		if _, err := n.call(test.at, "signed-roster-put", test.params); membership.Code(err) != test.code {
			t.Errorf("%s: %v", name, err)
		}
		if after := n.must(test.at, "signed-roster-get", rosterexchange.GetParams{TailnetID: org}); string(after) != string(before) {
			t.Errorf("%s changed the list", name)
		}
	}
	if err := n.submit(a, second, []row{declare(owner, second)}, renewed...); err != nil || !n.believes(a, second) {
		t.Errorf("control: %v", err)
	}
	if err := n.submit(a, owner, []row{declare(second, owner)}); membership.Code(err) != "ROSTER_SIGNER_CONFLICT" || !n.believes(a, second) {
		t.Errorf("back to an earlier key: %v", err)
	}
}

func TestKeyDoesNotOutliveItsManagingDevice(t *testing.T) {
	for name, test := range map[string]struct {
		before, after []string
		kept          bool
	}{
		"another one":               {[]string{"a"}, []string{"b"}, false},
		"two others":                {[]string{"a"}, []string{"b", "c"}, false},
		"only the second is left":   {[]string{"a", "b"}, []string{"b"}, false},
		"only the first is left":    {[]string{"a", "b"}, []string{"a"}, true},
		"one more":                  {[]string{"a"}, []string{"a", "b"}, true},
		"two more":                  {[]string{"a", "b"}, []string{"a", "b", "c"}, true},
		"the same one, given again": {[]string{"a"}, []string{"a"}, true},
	} {
		t.Run(name, func(t *testing.T) {
			n, a, b, c := trio(t)
			for _, d := range []*device{a, b, c} {
				n.give(d, active(a), active(b), active(c))
			}
			n.manage(test.before...)
			for _, d := range []*device{a, b, c} {
				if !n.believes(d, owner) {
					t.Fatalf("control: %s has no key before the change", d.id)
				}
			}
			n.manage(test.after...)
			for _, d := range []*device{a, b, c} {
				if n.believes(d, owner) != test.kept || len(n.list(d).Rows) != 3 {
					t.Errorf("%s: still has the key %v, %d rows", d.id, !test.kept, len(n.list(d).Rows))
				}
			}
		})
	}
}

func TestKeyOfADeviceThatDoesNotManageHereIsNotTaken(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		for _, d := range []*device{a, b, c} {
			n.give(d, active(a), active(b), active(c))
		}
		push := func(to *device) {
			talk, line := n.prove(a, to, nil)
			if !strings.Contains(line, "roster-digest") {
				t.Fatalf("control: %s", line)
			}
			talk.send("roster-push", map[string]any{"rows": []row{}, "addresses": map[string]string{}, "next": "", "changes": []row{declare(owner, second)}})
			if got := talk.read(); got.Event != "roster-accepted" {
				t.Fatalf("control: %+v", got)
			}
			talk.conn.Close()
		}
		push(b)
		n.manage("a", "b")
		n.must(c, "authority-set", membership.AuthoritySetParams{TailnetID: org, DeviceIDs: []string{"b"}})
		push(c)
		if !n.believes(b, second) || n.list(c).Signer != nil {
			t.Fatal("control: b has the changed key of a and c has none, whatever a says")
		}
		n.run(b)
		n.run(c)
		time.Sleep(time.Minute)
		if got := n.list(c).Signer; got != nil || len(n.seen("c", "b", "roster-exchange")) == 0 {
			t.Errorf("c asked b %d times and took a key: %v", len(n.seen("c", "b", "roster-exchange")), got != nil)
		}
		n.must(b, "authority-set", membership.AuthoritySetParams{TailnetID: org, DeviceIDs: []string{"b"}})
		if err := n.submit(b, third, nil, third.sign(a, "active", 1, 1), third.sign(b, "active", 1, 1), third.sign(c, "active", 1, 1)); err != nil {
			t.Fatal(err)
		}
		n.reaches("the key of b", 10*time.Second, func() bool { return n.believes(c, third) && n.list(c).Digest == n.list(b).Digest })
	})
}

func TestKeyStaysWhenItsManagingDeviceIsLeftAlone(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		all := []*device{a, b, c}
		n.put(a, active(a), active(b), active(c))
		n.put(b)
		n.put(c)
		for _, d := range all {
			n.run(d)
		}
		n.reaches("every pair", 10*time.Second, everyPair(all))
		n.manage("a", "b")
		n.manage("a")
		time.Sleep(time.Minute)
		for _, d := range all {
			if !n.believes(d, owner) {
				t.Errorf("%s lost the key of the device that still manages", d.id)
			}
		}
		n.reaches("every pair again", 10*time.Second, everyPair(all))
		for _, d := range all {
			if len(n.closed(d)) != 0 || n.list(d).Digest != n.list(a).Digest {
				t.Errorf("%s closed connections or has another list", d.id)
			}
		}
	})
}

func (n *mesh) spread(b *device, row row, devices ...*device) {
	n.t.Helper()
	if err := n.submit(b, second, nil, row); err != nil {
		n.t.Fatal(err)
	}
	n.reaches("a row of the second", 20*time.Second, func() bool {
		return !slices.ContainsFunc(devices, func(d *device) bool { return !n.has(d, row) })
	})
}

func TestListedDevicesNeedNoneOfSeveralManagingDevices(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := settled(t)
		b, c, d := all[1], all[2], all[3]
		n.spread(b, active2(second, c, 2), c, d)
		n.meet(c, d)
		n.cut("a", true)
		n.cut("b", true)
		time.Sleep(2 * membership.Lease)
		if n.status(c).MemberReady || n.status(d).MemberReady {
			t.Fatal("control: a lease is left")
		}
		n.connected(c, d)
		for _, each := range []*device{c, d} {
			n.restart(each)
			n.run(each)
		}
		n.connected(c, d)
		time.Sleep(2 * membership.Lease)
		n.connected(c, d)
	})
}

func TestRemovalByAnotherManagingDeviceIsRefusedAtOnce(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := settled(t)
		b, c, d := all[1], all[2], all[3]
		n.meet(c, d)
		n.cut("a", true)
		gone := second.sign(c, "device-removed", 1, 2)
		n.spread(b, gone, d)
		if !n.status(d).MemberReady {
			t.Fatal("control: the lease is over")
		}
		n.refuses(d, c)
		n.reaches("the removed device learns it", 2*time.Minute, func() bool { return n.has(c, gone) })
		n.refuses(c, d)
	})
}

func TestRowOfAManagingDeviceThatWasTakenOff(t *testing.T) {
	for _, state := range []string{"active", "device-removed"} {
		t.Run(state, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, all := settled(t)
				a, b, c, d := all[0], all[1], all[2], all[3]
				n.meet(c, d)
				signed := second.sign(c, state, 1, 2)
				n.spread(b, signed, d)
				n.cut("a", true)
				n.cut("b", true)
				if state == "active" {
					time.Sleep(2 * membership.Lease)
					if !d.admits(c) {
						t.Fatal("control: the row counts while its signer manages")
					}
				}
				n.must(d, "authority-set", membership.AuthoritySetParams{TailnetID: org, DeviceIDs: []string{"a"}})
				if !n.has(d, signed) || n.status(d).MemberReady != (state != "active") {
					t.Fatal("control: the row is kept, and only a removal is tested with a lease")
				}
				n.refuses(d, c)
				if state == "active" {
					n.push(a, d, nil, active2(owner, c, 3))
					if !d.admits(c) {
						t.Error("refused although the first one signed the row again")
					}
				}
			})
		})
	}
}

func (n *mesh) waiting(d *device, others ...*device) {
	n.t.Helper()
	n.refuses(d, others...)
	if s := n.status(d); s.MemberReady || len(s.Listed) != 0 || s.Code == nil || *s.Code != "ROSTER_DAMAGED" {
		n.t.Errorf("%s: status %+v", d.id, s)
	}
}

func TestManagingDeviceWithoutItsListWaitsForAnother(t *testing.T) {
	for i, name := range []string{"the first", "the second"} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, all := settled(t)
				keys := []signer{owner, second}
				lost, other, c, d := all[i], all[1-i], all[2], all[3]
				gone := keys[1-i].sign(c, "device-removed", 1, 2)
				if err := n.submit(other, keys[1-i], nil, gone); err != nil {
					t.Fatal(err)
				}
				n.reaches("control: the removal and the proofs", time.Minute, func() bool { return n.has(lost, gone) && lost.admits(d) && lost.admits(other) })
				n.set(func() { n.down[[2]string{"a", "b"}] = true })
				lost.stop()
				lost.spoil(t, lost.lists()...)
				n.open(lost)
				n.waiting(lost, other, c, d)
				n.run(lost)
				for range 10 {
					time.Sleep(time.Minute)
					n.waiting(lost, other, c, d)
				}
				n.must(d, "roster-fetch", membership.FetchParams{TailnetID: org})
				begin := rosterexchange.PutParams{TailnetID: org, Signer: keys[i].public(), First: true, Rows: []row{active2(keys[i], d, 9)}}
				if _, err := n.call(lost, "signed-roster-put", begin); membership.Code(err) != "MEMBERSHIP_STORE_INVALID" {
					t.Errorf("a new list was begun: %v", err)
				}
				n.set(func() { clear(n.down) })
				n.reaches("the list", 45*time.Second, func() bool { return !lost.m.SignedRosterDamaged() && n.has(lost, gone) })
				n.reaches("the others", time.Minute, func() bool { return lost.admits(other) && lost.admits(d) })
				n.refuses(lost, c)
				if !n.believes(lost, owner) || n.source(lost) != "a" {
					t.Errorf("key %v of %q", n.list(lost).Signer, n.source(lost))
				}
				if n.submit(lost, third, nil, active2(third, d, 9)) == nil {
					t.Error("a key that the list does not trust signed")
				}
				next := active2(keys[i], d, 3)
				if err := n.submit(lost, keys[i], nil, next); err != nil {
					t.Fatal(err)
				}
				n.reaches("a new row", 20*time.Second, func() bool { return n.has(other, next) })
			})
		})
	}
}

func TestManagingDeviceThatLosesItsListEndsConnections(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := settled(t)
		a, b, d := all[0], all[1], all[3]
		n.reaches("control: the proofs", time.Minute, func() bool { return a.admits(b) && a.admits(d) })
		judged := make(chan bool, 99)
		a.m.SetHooks(func(string, uint64, string) {
			select {
			case judged <- a.admits(d):
			default:
			}
		}, func() bool { return true })
		dir := filepath.Dir(a.path)
		if err := os.Chmod(dir, 0500); err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = os.Chmod(dir, 0700) })
		a.spoil(t, a.lists()...)
		if n.submit(a, owner, nil, active2(owner, d, 2)) == nil {
			t.Fatal("control: the write fails")
		}
		time.Sleep(time.Second)
		n.waiting(a, b, d)
		ended := false
		for len(judged) > 0 {
			ended = !<-judged || ended
		}
		if !ended {
			t.Error("nobody was told to judge the open connections again")
		}
		if err := os.Chmod(dir, 0700); err != nil {
			t.Fatal(err)
		}
		n.reaches("the list of the other one", 2*time.Minute, func() bool { return !a.m.SignedRosterDamaged() && a.admits(b) && a.admits(d) })
	})
}

func TestBothManagingDevicesWithoutTheirLists(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := settled(t)
		a, b, c, d := all[0], all[1], all[2], all[3]
		for _, each := range []*device{a, b} {
			each.stop()
			each.spoil(t, each.lists()...)
		}
		n.limit(240)
		for _, each := range []*device{a, b} {
			n.open(each)
			n.run(each)
			time.Sleep(500 * time.Millisecond)
		}
		time.Sleep(20 * time.Minute)
		n.rests(a, b)
		n.waiting(a, b, c, d)
		n.waiting(b, a, c, d)
		n.limit(0)
		n.manageOnly("a", a)
		if s := n.status(a); !s.MemberReady || s.Code != nil {
			t.Errorf("the only managing device still waits: %+v", s)
		}
		if err := n.submit(a, owner, nil, owned(owner, a, owner, "u", 5), owned(owner, b, second, "u", 5), active2(owner, c, 5), active2(owner, d, 5)); err != nil {
			t.Fatal(err)
		}
		n.reaches("the other one gets the new list", time.Minute, func() bool { return !b.m.SignedRosterDamaged() && n.believes(b, owner) })
		n.reaches("everybody", 2*time.Minute, func() bool { return a.admits(b) && a.admits(d) && b.admits(a) && b.admits(d) })
		a.stop()
		a.spoil(t, a.lists()...)
		n.open(a)
		if s := n.status(a); !s.MemberReady || a.m.SignedRosterDamaged() {
			t.Errorf("a managing device without others waits: %+v", s)
		}
	})
}

func TestRemovalByAnotherManagingDeviceIsRefusedBeforeTheMemberListHasIt(t *testing.T) {
	n, all := quartet(t)
	a, b, c, d := all[0], all[1], all[2], all[3]
	n.recordAll()
	for _, each := range all {
		n.give(each, active(a), active(b), active(c), active(d))
	}
	n.manage("a", "b", "c")
	for _, each := range all {
		n.restart(each)
		n.must(each, "roster-fetch", membership.FetchParams{TailnetID: org})
	}
	if s := n.status(b); !b.admits(d) || !b.m.AllowsAddress(d.address) || !slices.Contains(s.AuthorityDeviceIDs, "b") {
		t.Fatalf("control: b manages and admits d: %v", s.AuthorityDeviceIDs)
	}
	admitted := true
	b.m.SetHooks(func(string, uint64, string) { admitted = b.admits(d) || b.m.AllowsAddress(d.address) }, func() bool { return true })
	n.push(a, b, nil, removal(d))
	if s := n.status(b); !n.has(b, removal(d)) || !s.MemberReady || stateOf(s.Members, d) != "active" {
		t.Fatal("control: only the list of b has the removal")
	}
	if admitted {
		t.Error("the open connections would stay")
	}
	n.refuses(b, d)
}
