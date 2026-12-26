// Organizations with several managing devices.
//
// quartet makes devices a, b and c, which manage when a test says so, and the member d.
// push hands rows and declarations to a device over a proved control connection.
//
// Only the managing device whose key a device already holds can sign here, so the removal
// that comes from another managing device is signed by a and judged by b.
package rostertest

import (
	"encoding/json"
	"os"
	"slices"
	"strings"
	"testing"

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
