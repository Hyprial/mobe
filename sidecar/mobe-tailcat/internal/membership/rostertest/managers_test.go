// Organizations with several managing devices.
//
// quartet makes devices a, b and c, which manage when a test says so, and the member d.
// push hands rows and declarations to a device over a proved control connection.
// owned is the row of a device with an account and a signing key. settled is an
// organization in which a, the first managing device, confirmed b, whose key is second,
// and every device has the list; c is pinned to b, as a member that b invited.
// waiting checks that a managing device whose list is lost refuses the others and says why.
// spread lets b sign a row with second and waits until the given devices have it.
// The device tables of a and b count their revisions apart. A device that was pinned to b
// and is then pinned to a may therefore not take the table of a, and no test asks for it.
// The exchange of the list needs no lease.
//
// removedBySecond is one in which b removed d while a was away and then lost its place; c
// has that removal and a never saw it. meets gives the answer that a device gets after it
// proved itself, shown what the first one tells about such removals.
package rostertest

import (
	"crypto/ed25519"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"testing/synctest"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/rosterexchange"
)

func quartet(t *testing.T) (*mesh, []*device) {
	t.Helper()
	n := newMesh(t)
	all := []*device{newDevice("a"), newDevice("b"), newDevice("c"), newDevice("d")}
	n.network(all...)
	return n, all
}

func (n *mesh) push(from, to *device, changes []row, rows ...row) {
	n.t.Helper()
	c, line := n.prove(from, to, nil)
	defer c.conn.Close()
	if !strings.Contains(line, "roster-digest") {
		n.t.Fatalf("%s to %s: %s", from.id, to.id, line)
	}
	c.send("roster-push", map[string]any{"rows": append([]row{}, rows...), "addresses": map[string]string{}, "next": "", "changes": append([]row{}, changes...)})
	if got := c.read(); got.Event != "roster-accepted" {
		n.t.Fatalf("%s to %s: %+v", from.id, to.id, got)
	}
}

func (n *mesh) source(d *device) string {
	n.t.Helper()
	var id string
	if raw, ok := n.saved(d)["source"]; ok && json.Unmarshal(raw, &id) != nil {
		n.t.Fatalf("source of %s: %s", d.id, raw)
	}
	return id
}

func TestKeyEndsWithTheManagingDeviceThatItBelongsTo(t *testing.T) {
	n, all := quartet(t)
	a, b, c, d := all[0], all[1], all[2], all[3]
	for _, each := range all {
		n.give(each, active(a), active(b), active(c), active(d))
	}
	n.manage("a", "b", "c")
	for _, each := range all {
		n.restart(each)
		n.must(each, "roster-fetch", membership.FetchParams{TailnetID: org})
		if n.source(each) != "a" || !n.believes(each, owner) {
			t.Fatalf("%s does not know that the key belongs to a: %q", each.id, n.source(each))
		}
	}
	for _, each := range all[1:] {
		n.push(a, each, nil, owner.sign(a, "active", 1, 2))
		if !n.has(each, owner.sign(a, "active", 1, 2)) {
			t.Fatalf("control: %s takes a row of a while a manages", each.id)
		}
	}
	n.manage("b", "c")
	for _, each := range all[1:] {
		n.push(a, each, nil, owner.sign(a, "active", 1, 3))
		if n.has(each, owner.sign(a, "active", 1, 3)) {
			t.Errorf("%s took a new row of a device that no longer manages", each.id)
		}
		if got := n.list(each); got.Signer != nil || len(got.Rows) != 4 || n.source(each) != "" {
			t.Errorf("%s: key %v, source %q, %d rows", each.id, got.Signer, n.source(each), len(got.Rows))
		}
	}
}

func TestKeyOfUnknownSourceEndsWithAnyManagingDevice(t *testing.T) {
	n, all := quartet(t)
	a, b := all[0], all[1]
	n.manage("a", "b", "c")
	n.give(b, active(a), active(b))
	n.must(b, "authority-set", membership.AuthoritySetParams{TailnetID: org, DeviceIDs: []string{"a", "b", "c", "d"}})
	if !n.believes(b, owner) || n.source(b) != "" {
		t.Fatal("control: a file without a source is read and used")
	}
	n.must(b, "authority-set", membership.AuthoritySetParams{TailnetID: org, DeviceIDs: []string{"a", "b", "c"}})
	if n.believes(b, owner) || len(n.list(b).Rows) != 2 {
		t.Error("a key that may belong to the removed device stayed")
	}
}

func TestSourceWithoutAKeyIsDamage(t *testing.T) {
	n, all := quartet(t)
	b := all[1]
	n.give(b)
	path := b.path + ".signed-roster"
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	key := `"signer":"` + owner.public() + `"`
	for with, damaged := range map[string]bool{key + `,"source":"a"`: false, `"signer":null,"source":"a"`: true} {
		b.write(t, strings.Replace(string(data), key, with, 1))
		n.restart(b)
		if _, err := n.call(b, "signed-roster-get", rosterexchange.GetParams{TailnetID: org}); (err != nil) != damaged || damaged && membership.Code(err) != "MEMBERSHIP_STORE_INVALID" {
			t.Errorf("%s: %v", with, err)
		}
	}
}

func owned(by signer, d *device, key signer, uid any, n int) row {
	return by.sign(d, "active", 1, n, func(f map[string]any) {
		f["uid"], f["deviceUid"], f["signingPublic"] = uid, strings.Repeat("ab", 16), key.public()
	})
}

func vouch(by signer, device string, key signer) row {
	raw, _ := json.Marshal(map[string]any{"v": 1, "org": org, "previous": by.public(), "signer": key.public(), "device": device})
	return row{Raw: raw, Signature: ed25519.Sign(by.private, slices.Concat([]byte("mobe-org-roster-signer-v1\x00"), raw))}
}

func (n *mesh) cut(id string, down bool) {
	n.set(func() {
		for _, other := range n.order {
			n.down[[2]string{id, other}] = down
		}
	})
}

func (n *mesh) agree(devices ...*device) func() bool {
	return func() bool {
		return !slices.ContainsFunc(devices, func(d *device) bool { return n.list(d).Digest != n.list(devices[0]).Digest })
	}
}

func settled(t *testing.T) (*mesh, []*device) {
	t.Helper()
	n, all := quartet(t)
	a, b, c, d := all[0], all[1], all[2], all[3]
	n.must(c, "signed-roster-put", rosterexchange.PutParams{TailnetID: org, Rows: []row{}})
	n.repin(c, b)
	n.restart(c)
	n.manage("a", "b")
	n.must(c, "roster-fetch", membership.FetchParams{TailnetID: org})
	n.must(a, "signed-roster-put", rosterexchange.PutParams{TailnetID: org, Signer: owner.public(), First: true, Changes: []row{vouch(owner, "b", second)},
		Rows: []row{owned(owner, a, owner, "u", 1), owned(owner, b, second, "u", 1), active(c), active(d)}})
	for _, each := range all[1:] {
		n.must(each, "signed-roster-put", rosterexchange.PutParams{TailnetID: org, Rows: []row{}})
	}
	for _, each := range all {
		n.run(each)
	}
	n.reaches("the first list", 20*time.Second, func() bool {
		return n.believes(b, owner) && n.believes(c, owner) && n.believes(d, owner) && n.agree(all...)()
	})
	return n, all
}

func TestEitherManagingDeviceSignsWhileTheOtherIsAway(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := settled(t)
		a, b, c, d := all[0], all[1], all[2], all[3]
		x, y := newDevice("x"), newDevice("y")
		n.cut("a", true)
		if err := n.submit(b, second, nil, active2(second, x, 1), active2(second, y, 1)); err != nil {
			t.Fatal(err)
		}
		n.reaches("two devices added by the second", 10*time.Second, func() bool {
			return n.has(c, active2(second, x, 1)) && n.has(d, active2(second, x, 1)) && n.has(d, active2(second, y, 1))
		})
		if err := n.submit(b, second, nil, second.sign(x, "device-removed", 1, 2)); err != nil {
			t.Fatal(err)
		}
		n.reaches("a removal by the second", 10*time.Second, func() bool { return n.agree(b, c, d)() && n.has(d, second.sign(x, "device-removed", 1, 2)) })
		n.cut("a", false)
		n.reaches("the first one comes back", time.Minute, n.agree(all...))
		n.cut("b", true)
		if err := n.submit(a, owner, nil, owner.sign(y, "device-removed", 1, 2)); err != nil {
			t.Fatal(err)
		}
		n.reaches("a removal by the first", 10*time.Second, func() bool { return n.agree(a, c, d)() && n.has(c, owner.sign(y, "device-removed", 1, 2)) })
		if len(n.list(b).Voided)+len(n.list(d).Voided) != 0 {
			t.Error("a row counts as void although every device has it")
		}
	})
}

func active2(by signer, d *device, n int) row { return by.sign(d, "active", 1, n) }

func TestConfirmationThatDoesNotCount(t *testing.T) {
	for name, test := range map[string]struct {
		vouched func(c *device) row
		row     func(c *device) row
		others  []row
		managed []string
		counts  bool
	}{
		"control":                      {counts: true},
		"signed by a confirmed device": {vouched: func(*device) row { return vouch(second, "c", third) }, others: []row{vouch(owner, "b", second)}},
		"another account":              {row: func(c *device) row { return owned(owner, c, third, "other", 2) }},
		"no known account":             {row: func(c *device) row { return owned(owner, c, third, nil, 2) }},
		"a removed device": {row: func(c *device) row {
			return owner.sign(c, "device-removed", 1, 2, func(f map[string]any) {
				f["uid"], f["deviceUid"], f["signingPublic"] = "u", strings.Repeat("ab", 16), third.public()
			})
		}},
		"another key than the row":          {row: func(c *device) row { return owned(owner, c, second, "u", 2) }},
		"the row is signed by the device":   {row: func(c *device) row { return owned(third, c, third, "u", 2) }},
		"a device that is not managing":     {managed: []string{"a", "b"}},
		"a confirmation of another network": {},
	} {
		t.Run(name, func(t *testing.T) {
			n, all := quartet(t)
			a, b, c, d := all[0], all[1], all[2], all[3]
			n.give(d, owned(owner, a, owner, "u", 1), owned(owner, b, second, "u", 1), active(c), active(d))
			if test.managed == nil {
				test.managed = []string{"a", "b", "c"}
			}
			n.manage(test.managed...)
			own, vouched := owned(owner, c, third, "u", 2), vouch(owner, "c", third)
			if test.row != nil {
				own = test.row(c)
			}
			if test.vouched != nil {
				vouched = test.vouched(c)
			}
			if name == "a confirmation of another network" {
				raw := []byte(strings.Replace(string(vouch(owner, "c", third).Raw), `"org":"root"`, `"org":"other"`, 1))
				vouched = row{Raw: raw, Signature: ed25519.Sign(owner.private, slices.Concat([]byte("mobe-org-roster-signer-v1\x00"), raw))}
			}
			n.push(a, d, test.others)
			n.push(a, d, []row{vouched}, own)
			signedByC := third.sign(newDevice("x"), "active", 1, 1)
			n.push(a, d, nil, signedByC)
			if n.has(d, signedByC) != test.counts || !n.believes(d, owner) {
				t.Errorf("a row of c was taken: %v, want %v", !test.counts, test.counts)
			}
		})
	}
}

func TestRowOfAManagingDeviceComesOnlyFromTheFirst(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := settled(t)
		a, b, d := all[0], all[1], all[3]
		for _, victim := range []*device{a, b} {
			taken := second.sign(victim, "device-removed", 1, 9)
			n.push(b, d, nil, taken)
			if n.has(d, taken) {
				t.Errorf("the second managing device removed %s", victim.id)
			}
		}
		if n.push(b, d, nil, second.sign(d, "active", 1, 9)); !n.has(d, second.sign(d, "active", 1, 9)) {
			t.Error("control: it signs the row of a member")
		}
	})
}

func TestRemovedManagingDeviceSignsNothingNew(t *testing.T) {
	for _, how := range []string{"removed", "no longer managing"} {
		synctest.Test(t, func(t *testing.T) {
			n, all := settled(t)
			a, b, c, d := all[0], all[1], all[2], all[3]
			x, y := newDevice("x"), newDevice("y")
			if err := n.submit(b, second, nil, active2(second, x, 1)); err != nil {
				t.Fatal(err)
			}
			n.reaches("the row of the second", 10*time.Second, func() bool { return n.has(a, active2(second, x, 1)) && n.has(d, active2(second, x, 1)) })
			n.cut("b", true)
			if how == "removed" {
				gone := owner.sign(b, "device-removed", 1, 2, func(f map[string]any) {
					f["uid"], f["deviceUid"], f["signingPublic"] = "u", strings.Repeat("ab", 16), second.public()
				})
				if err := n.submit(a, owner, nil, active2(owner, x, 2), gone); err != nil {
					t.Fatal(err)
				}
				n.reaches("the removal", 10*time.Second, func() bool { return n.has(d, gone) && n.has(d, active2(owner, x, 2)) })
			} else {
				n.must(d, "authority-set", membership.AuthoritySetParams{TailnetID: org, DeviceIDs: []string{"a"}})
				if !n.has(d, active2(second, x, 1)) || !n.believes(d, owner) {
					t.Error("a row that was already kept is gone")
				}
			}
			n.push(a, d, nil, active2(second, y, 1))
			if n.has(d, active2(second, y, 1)) {
				t.Error("a new row of the second device was taken")
			}
			if how == "removed" {
				c.stop()
				for _, path := range c.lists() {
					if err := os.Remove(path); err != nil {
						t.Fatal(err)
					}
				}
				n.open(c)
				n.must(c, "authority-set", membership.AuthoritySetParams{TailnetID: org, DeviceIDs: []string{"a"}})
				n.must(c, "signed-roster-put", rosterexchange.PutParams{TailnetID: org, Rows: []row{}})
				n.run(c)
				n.reaches("a new member has every row", 20*time.Second, func() bool { return n.believes(c, owner) && n.agree(a, c)() })
			}
		})
	}
}

func TestRowThatNeverReachedTheFirstIsVoidAndKeptToBeDoneAgain(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := settled(t)
		a, b, c, d := all[0], all[1], all[2], all[3]
		x := newDevice("x")
		lost := active2(second, x, 1)
		n.cut("a", true)
		if err := n.submit(b, second, nil, lost); err != nil {
			t.Fatal(err)
		}
		n.reaches("the row", 10*time.Second, func() bool { return n.has(c, lost) && n.has(d, lost) })
		n.cut("b", true)
		for _, each := range all {
			n.must(each, "authority-set", membership.AuthoritySetParams{TailnetID: org, DeviceIDs: []string{"a"}})
		}
		n.set(func() { clear(n.down) })
		n.reaches("one list everywhere", 3*time.Minute, func() bool { return n.agree(all...)() && !n.has(d, lost) })
		voided := func() bool {
			got := n.list(b).Voided
			return len(got) == 1 && got[0] == x.id
		}
		if !voided() || len(n.list(d).Voided)+len(n.list(a).Voided) != 0 {
			t.Errorf("b has %d void rows, the others %d", len(n.list(b).Voided), len(n.list(d).Voided)+len(n.list(a).Voided))
		}
		b.stop()
		n.open(b)
		if !voided() {
			t.Error("the void row is forgotten after a restart")
		}
		n.run(b)
		if err := n.submit(a, owner, nil, active2(owner, x, 1)); err != nil {
			t.Fatal(err)
		}
		n.reaches("it is done again", 2*time.Minute, func() bool { return len(n.list(b).Voided) == 0 && n.agree(all...)() })
	})
}

func TestRemovedManagingDeviceStillNamesItsVoidRows(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := settled(t)
		a, b := all[0], all[1]
		x := newDevice("x")
		n.cut("b", true)
		if err := n.submit(b, second, nil, active2(second, x, 1)); err != nil {
			t.Fatal(err)
		}
		if len(n.list(b).Voided) != 0 {
			t.Error("control: the row counts while b manages")
		}
		gone := owner.sign(b, "device-removed", 1, 2, func(f map[string]any) {
			f["uid"], f["deviceUid"], f["signingPublic"] = "u", strings.Repeat("ab", 16), second.public()
		})
		if err := n.submit(a, owner, nil, gone); err != nil {
			t.Fatal(err)
		}
		n.set(func() { clear(n.down) })
		n.reaches("b learns its removal", 2*time.Minute, func() bool { return n.has(b, gone) })
		if got := n.list(b).Voided; len(got) != 1 || got[0] != x.id {
			t.Errorf("%d void rows", len(got))
		}
	})
}

func TestNewKeyOfTheFirstNeedsNewConfirmations(t *testing.T) {
	for _, again := range []bool{true, false} {
		synctest.Test(t, func(t *testing.T) {
			n, all := settled(t)
			a, b, c, d := all[0], all[1], all[2], all[3]
			changes := []row{declare(owner, third)}
			if again {
				changes = append(changes, vouch(third, "b", second))
			}
			if err := n.submit(a, third, changes, owned(third, a, third, "u", 2), owned(third, b, second, "u", 2), active2(third, c, 2), active2(third, d, 2)); err != nil {
				t.Fatal(err)
			}
			n.reaches("the new key", 10*time.Second, func() bool { return n.believes(d, third) && n.believes(b, third) && n.agree(all...)() })
			x := active2(second, newDevice("x"), 1)
			if err := n.submit(b, second, nil, x); (err == nil) != again {
				t.Errorf("confirmed again %v: %v", again, err)
			}
			n.push(b, d, nil, x)
			if n.has(d, x) != again {
				t.Errorf("confirmed again %v, but the row was taken %v", again, !again)
			}
		})
	}
}

func TestConfirmationSurvivesARestart(t *testing.T) {
	n, all := quartet(t)
	a, b, c, d := all[0], all[1], all[2], all[3]
	n.give(d, owned(owner, a, owner, "u", 1), owned(owner, b, second, "u", 1), active(c), active(d))
	n.manage("a", "b")
	n.push(a, d, []row{vouch(owner, "b", second)}, active2(second, c, 2))
	n.restart(d)
	n.must(d, "roster-fetch", membership.FetchParams{TailnetID: org})
	n.push(a, d, nil, active2(second, c, 3))
	if got := n.list(d); !n.has(d, active2(second, c, 3)) || got.Source != "a" || len(got.Changes) != 1 {
		t.Errorf("source %q, %d declarations", got.Source, len(got.Changes))
	}
}

func TestOnlyTheFirstOfSeveralBeginsAList(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := quartet(t)
		a, b, d := all[0], all[1], all[3]
		n.manage("a", "b")
		if err := n.submit(a, owner, nil, active(a)); membership.Code(err) != "AUTHORITY_REQUIRED" {
			t.Errorf("a key without the order: %v", err)
		}
		n.must(b, "signed-roster-put", rosterexchange.PutParams{TailnetID: org, Rows: []row{}})
		if !n.list(b).Waiting || !n.list(a).Waiting {
			t.Error("nobody was asked and nothing is waited for")
		}
		n.must(a, "signed-roster-put", rosterexchange.PutParams{TailnetID: org, Signer: owner.public(), First: true, Rows: []row{active(a), active(b), active(d)}})
		n.cut("d", true)
		n.run(a)
		n.run(b)
		n.reaches("the key of the first at the second", 20*time.Second, func() bool { return n.believes(b, owner) && n.source(b) == "a" })
		n.reaches("everybody was asked once", time.Minute, func() bool { return !n.list(b).Waiting && !n.list(a).Waiting })
		if err := n.submit(b, second, nil, active2(second, d, 2)); membership.Code(err) != "AUTHORITY_REQUIRED" {
			t.Errorf("a key that was not confirmed: %v", err)
		}
	})
}

func (n *mesh) meets(from, to *device) string {
	n.t.Helper()
	c, line := n.prove(from, to, nil)
	c.conn.Close()
	return line
}

func (n *mesh) manageOnly(id string, devices ...*device) {
	n.t.Helper()
	for _, each := range devices {
		n.must(each, "authority-set", membership.AuthoritySetParams{TailnetID: org, DeviceIDs: []string{id}})
	}
}

func (n *mesh) shown(d *device) string {
	n.t.Helper()
	var got struct {
		Held json.RawMessage `json:"held"`
	}
	if err := json.Unmarshal(n.must(d, "signed-roster-get", rosterexchange.GetParams{TailnetID: org}), &got); err != nil {
		n.t.Fatal(err)
	}
	return string(got.Held)
}

func removedBySecond(t *testing.T) (*mesh, []*device) {
	t.Helper()
	n, all := settled(t)
	b, c, d := all[1], all[2], all[3]
	gone := second.sign(d, "device-removed", 1, 2)
	n.cut("a", true)
	if err := n.submit(b, second, nil, gone); err != nil {
		t.Fatal(err)
	}
	n.reaches("the removal", 10*time.Second, func() bool { return n.has(c, gone) })
	n.cut("b", true)
	n.manageOnly("a", all...)
	if !strings.Contains(n.meets(d, c), "roster-removed") {
		t.Fatal("control: the removal counts before the list of the first one arrives")
	}
	n.set(func() { clear(n.down) })
	n.reaches("one list everywhere", 3*time.Minute, func() bool { return n.agree(all...)() && n.has(c, active(d)) })
	return n, all
}

func TestRemovalOutlivesThePlaceOfItsSigner(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := removedBySecond(t)
		a, c, d := all[0], all[2], all[3]
		if !strings.Contains(n.meets(d, c), "roster-removed") {
			t.Error("the removed device is let in again")
		}
		n.restart(c)
		if !strings.Contains(n.meets(d, c), "roster-removed") {
			t.Error("the removed device is let in after a restart")
		}
		n.run(c)
		n.reaches("the first one learns who signed", 2*time.Minute, func() bool { return n.shown(a) == `[{"deviceId":"d","signedBy":"b"}]` })
		if !strings.Contains(n.meets(d, a), "roster-digest") || n.shown(c) != "" {
			t.Error("the first one took the removal by itself, or another device shows it")
		}
		files := func() string {
			out := ""
			for _, each := range all {
				data, err := os.ReadFile(each.path + ".signed-roster")
				if err != nil {
					t.Fatal(err)
				}
				out += string(data)
			}
			return out
		}
		time.Sleep(2 * time.Minute)
		before := files()
		time.Sleep(5 * time.Minute)
		if files() != before || !n.agree(all...)() {
			t.Error("the devices do not come to rest")
		}
	})
}

func TestFirstManagingDeviceEndsAHeldRemoval(t *testing.T) {
	for name, test := range map[string]struct {
		state  string
		join   int
		answer string
	}{
		"a later join":    {"active", 2, "roster-digest"},
		"its own removal": {"device-removed", 1, "roster-removed"},
		"the same join":   {"active", 1, "roster-removed"},
	} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, all := removedBySecond(t)
				a, c, d := all[0], all[2], all[3]
				n.reaches("the first one learns it", 2*time.Minute, func() bool { return n.shown(a) != "" })
				next := owner.sign(d, test.state, test.join, 7)
				if err := n.submit(a, owner, nil, next); err != nil {
					t.Fatal(err)
				}
				n.reaches("the decision", 2*time.Minute, func() bool { return n.has(c, next) })
				ended := name != "the same join"
				if !strings.Contains(n.meets(d, c), test.answer) || (len(n.saved(c)["held"]) == 0) != ended || (n.shown(a) == "") != ended {
					t.Errorf("held %s, shown %s", n.saved(c)["held"], n.shown(a))
				}
			})
		})
	}
}

func TestRemovalThatArrivesAfterItsSignerLostItsPlace(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := settled(t)
		a, b, c, d := all[0], all[1], all[2], all[3]
		n.cut("b", true)
		n.manageOnly("a", all...)
		late := second.sign(d, "device-removed", 1, 2)
		n.push(b, c, nil, late)
		for to, row := range map[*device]row{c: late, a: third.sign(d, "device-removed", 1, 2)} {
			talk, _ := n.prove(b, to, nil)
			talk.send("roster-push", map[string]any{"rows": []any{}, "addresses": map[string]string{}, "next": "", "changes": []any{}, "held": []any{row}})
			if got := talk.read(); got.Event != "roster-accepted" {
				t.Fatalf("control: %+v", got)
			}
			talk.conn.Close()
		}
		time.Sleep(2 * time.Minute)
		if n.has(c, late) || len(n.saved(c)["held"]) != 0 || !strings.Contains(n.meets(d, c), "roster-digest") {
			t.Error("a removal that came too late was taken")
		}
		if n.shown(a) != "" || n.shown(c) != "" {
			t.Error("a removal that nobody can check is shown")
		}
	})
}

func TestRemovalOfTheFirstOutlivesItsPlace(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := settled(t)
		a, b, c, d := all[0], all[1], all[2], all[3]
		gone := owner.sign(d, "device-removed", 1, 2)
		n.cut("b", true)
		if err := n.submit(a, owner, nil, gone); err != nil {
			t.Fatal(err)
		}
		n.reaches("the removal", 10*time.Second, func() bool { return n.has(c, gone) })
		n.cut("a", true)
		n.manageOnly("b", all[1:]...)
		if err := n.submit(b, second, nil, owned(second, a, owner, "u", 2), owned(second, b, second, "u", 2), active2(second, c, 2), active2(second, d, 2)); err != nil {
			t.Fatal(err)
		}
		n.set(func() { n.down[[2]string{"b", "c"}] = false })
		n.reaches("the list of the next one", 2*time.Minute, func() bool { return n.believes(c, second) && n.agree(b, c)() })
		if !strings.Contains(n.meets(d, c), "roster-removed") {
			t.Error("the removed device is let in again")
		}
		n.reaches("the next one learns who signed", 2*time.Minute, func() bool { return n.shown(b) == `[{"deviceId":"d","signedBy":"a"}]` })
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
		n.reaches("the removed device learns it", 20*time.Second, func() bool { return n.has(c, gone) })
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
		for _, each := range []*device{a, b} {
			n.open(each)
			n.run(each)
		}
		time.Sleep(20 * time.Minute)
		n.waiting(a, b, c, d)
		n.waiting(b, a, c, d)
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
