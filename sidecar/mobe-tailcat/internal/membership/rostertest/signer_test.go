// Where a device takes the signing key from, how it changes, and what a new key does to
// the rows and to the connections that are already proved.
//
// The network is the usual one: device a is the managing device. submit is a put with
// any key; every row of a new key is numbered like the row it replaces, plus one.
// digestFrom answers for a device with a digest frame that the test wrote.
//
// Pinning again ends the control connections after the key is gone and before the new pin
// is stored. watched uses that as a stopping point: it starts the exchange there and
// waits for a key to arrive. None may arrive, so the wait only gives a fault time to show.
package rostertest

import (
	"crypto/ed25519"
	"encoding/json"
	"net"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"testing/synctest"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/rosterexchange"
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
	n.must(d, "authority-repin", membership.RepinParams{OperationID: "repin", TailnetID: org, Authority: pin, ExpectedRevision: status.Tailnets[0].Revision, Confirmed: true})
	if got := n.saved(d); string(got["signer"]) != "null" || string(got["offered"]) != "null" {
		n.t.Fatalf("%s kept a key after the managing device was pinned again", d.id)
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
		if c.reply(hello, "roster-challenge", map[string]any{"nonce": make([]byte, 32)}) != nil {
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
				if tap.reply(hello, "roster-challenge", map[string]any{"nonce": make([]byte, 32)}) != nil {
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

type watched struct {
	net.Conn
	once    sync.Once
	closing func()
}

func (w *watched) Close() error {
	w.once.Do(w.closing)
	return w.Conn.Close()
}

func TestNoKeyArrivesBeforeTheNewPinIsStored(t *testing.T) {
	for name, had := range map[string]bool{"had a key": true, "had none": false} {
		t.Run(name, func(t *testing.T) {
			n, a, b, c := trio(t)
			n.put(a, active(a), active(b), active(c))
			if had {
				n.give(c, active(a), active(b), active(c))
			} else {
				n.put(c)
			}
			signer := func() string { return string(n.saved(c)["signer"]) }
			near, far := net.Pipe()
			t.Cleanup(func() { near.Close() })
			paused := false
			go c.m.ServeControl(&watched{Conn: far, closing: func() {
				paused = true
				if got := signer(); got != "null" {
					t.Errorf("connections end before the key is gone: %s", got)
				}
				n.run(c)
				for end := time.Now().Add(2 * time.Second); signer() == "null" && time.Now().Before(end); {
					time.Sleep(20 * time.Millisecond)
				}
			}}, b.keyTo(c.serverPublic()))
			waiting := newTalk(t, near)
			waiting.send("roster-exchange", hello("b", nil))
			nonceOf(t, waiting.read())
			n.repin(c, b)
			if !paused {
				t.Fatal("control: no pause between the key and the pin")
			}
			c.stop()
			if got := signer(); got != "null" {
				t.Errorf("the earlier device's key came back: %s", got)
			}
		})
	}
}

func TestPinStaysWhenTheKeyCannotBeCleared(t *testing.T) {
	n := newMesh(t)
	a, b := newDevice("a"), newDevice("b")
	n.network(a, b)
	n.give(b, active(a), active(b))
	path := b.path + ".signed-roster"
	good, err := os.ReadFile(path)
	if err != nil || os.Remove(path) != nil || os.Mkdir(path, 0700) != nil || os.WriteFile(filepath.Join(path, "x"), nil, 0600) != nil {
		t.Fatal("no obstacle")
	}
	pins := func() string {
		data, err := os.ReadFile(b.path)
		if err != nil {
			t.Fatal(err)
		}
		return string(data)
	}
	before := pins()
	p := membership.RepinParams{OperationID: "repin", TailnetID: org, ExpectedRevision: 1, Confirmed: true,
		Authority: membership.Authority{Owner: "owner-b", DeviceID: "b", MasterPublic: b.masterPublic(), ServerPublic: b.serverPublic(), Address: b.address, ControlPort: 7448}}
	for range 2 {
		if _, err := n.call(b, "authority-repin", p); membership.Code(err) != "MEMBERSHIP_STORE_INVALID" {
			t.Errorf("the key stayed and pinning again reported %v", err)
		}
	}
	if pins() != before {
		t.Error("the new pin is stored although the key stayed")
	}
	if os.RemoveAll(path) != nil || os.WriteFile(path, good, 0600) != nil {
		t.Fatal("control: the file is whole again")
	}
	n.restart(b)
	if !n.believes(b, owner) {
		t.Error("control: the earlier pin and its key still belong together")
	}
	n.must(b, "authority-repin", p)
	n.restart(b)
	if got := n.list(b); got.Signer != nil || len(got.Rows) != 2 {
		t.Errorf("after a restart: key %v, %d rows", got.Signer, len(got.Rows))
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

func TestSeveralManagingDevicesGiveNoFirstKey(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.put(a, active(a), active(b), active(c))
		n.give(b, active(a), active(b), active(c))
		n.put(c)
		several := func(ids ...string) {
			for _, d := range []*device{a, b, c} {
				n.must(d, "authority-set", membership.AuthoritySetParams{TailnetID: org, DeviceIDs: ids})
			}
		}
		several("a", "b")
		for _, d := range []*device{a, b, c} {
			n.run(d)
		}
		if err := n.submit(a, owner, nil, active(a)); membership.Code(err) != "AUTHORITY_REQUIRED" {
			t.Errorf("a key with several managing devices: %v", err)
		}
		n.put(c)
		time.Sleep(2 * time.Minute)
		if n.list(c).Signer != nil || len(n.seen("c", "a", "roster-exchange"))+len(n.seen("c", "b", "roster-exchange")) != 0 {
			t.Error("a first key was looked for with several managing devices")
		}
		if !n.believes(a, owner) || !n.believes(b, owner) || !a.admits(b) || !b.admits(a) {
			t.Error("a key that was already there stopped working")
		}
		several("a")
		n.reaches("the key", 10*time.Second, func() bool { return n.believes(c, owner) })
	})
}
