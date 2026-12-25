// The schedule, the exchange of lists between running stores, and the two files.
package rostertest

import (
	"encoding/json"
	"fmt"
	"math/rand/v2"
	"net"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/rosterexchange"
)

func everyPair(devices []*device, but ...*device) func() bool {
	return func() bool {
		for _, d := range devices {
			for _, from := range devices {
				if d != from && !slices.Contains(but, d) && !slices.Contains(but, from) && !d.admits(from) {
					return false
				}
			}
		}
		return true
	}
}

func TestEveryPairIsRecognizedWithoutKeyReports(t *testing.T) {
	for _, first := range []int{0, 1, 2} {
		synctest.Test(t, func(t *testing.T) {
			n, a, b, c := trio(t)
			devices := []*device{a, b, c}
			for i := range devices {
				d := devices[(first+i)%3]
				if d == a {
					n.put(a, active(a), active(b), active(c))
				} else {
					n.put(d)
				}
				n.run(d)
				time.Sleep(time.Second)
			}
			n.reaches("every pair", 10*time.Second, everyPair(devices))
			if n.list(a).Digest != n.list(b).Digest || n.list(b).Digest != n.list(c).Digest || len(n.list(c).Rows) != 3 {
				t.Error("the lists differ")
			}
		})
	}
}

func TestWithoutAListNothingChanges(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		for _, d := range []*device{a, b, c} {
			n.run(d)
		}
		time.Sleep(3 * time.Minute)
		for _, from := range n.order {
			for _, to := range n.order {
				if len(n.seen(from, to, "roster-exchange")) > 0 {
					t.Errorf("%s dialed %s for a list", from, to)
				}
			}
		}
		if a.admits(b) || b.admits(c) {
			t.Error("a key was recognized without a report")
		}
		if got := n.list(a); len(got.Rows) != 0 || got.Signer != nil {
			t.Error("an empty list has content")
		}
		if _, err := os.Lstat(a.path + ".signed-roster"); !os.IsNotExist(err) {
			t.Errorf("a file was written: %v", err)
		}
	})
}

func TestOwnerAwayRightAfterTheNewDeviceHasTheList(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.give(b, active(a), active(b))
		n.run(b)
		n.give(c, active(a), active(b), active(c))
		n.set(func() { n.down[[2]string{"a", "b"}], n.down[[2]string{"a", "c"}] = true, true })
		n.run(c)
		n.reaches("b and c", 10*time.Second, everyPair([]*device{a, b, c}, a))
		if !n.has(b, active(c)) {
			t.Error("b did not learn the new device from itself")
		}
	})
}

func TestNewRowFetchesTheMemberListAtOnce(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, _ := trio(t)
		n.give(b, active(a), active(b))
		n.run(b)
		time.Sleep(5 * time.Second)
		before := len(n.seen("b", "a", "roster-fetch"))
		n.give(b, active(newDevice("d")))
		time.Sleep(time.Second)
		if got := len(n.seen("b", "a", "roster-fetch")); got != before+1 {
			t.Errorf("%d member list reads after a new row, want 1", got-before)
		}
	})
}

func TestChangedRowEndsTheConnection(t *testing.T) {
	spare := newDevice("spare")
	for name, test := range map[string]struct {
		row   func(b *device) row
		ends  bool
		again bool
	}{
		"joined again": {func(b *device) row { return owner.sign(b, "active", 2, 2) }, true, true},
		"another key": {func(b *device) row {
			return owner.sign(b, "active", 1, 2, func(f map[string]any) { f["masterPublic"] = spare.masterPublic() })
		}, true, false},
		"device removed": {func(b *device) row { return owner.sign(b, "device-removed", 1, 2) }, true, false},
		"member removed": {func(b *device) row { return owner.sign(b, "member-removed", 1, 2) }, true, false},
		"other spaces": {func(b *device) row {
			return owner.sign(b, "active", 1, 2, func(f map[string]any) { f["spaces"] = []string{"s"} })
		}, false, true},
	} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, a, b, _ := trio(t)
				n.put(a, active(a), active(b))
				n.put(b)
				n.prove(b, a, nil)
				if key := recordedKey(n.status(a).Members, b, a); key != "" || !a.admits(b) || len(n.closed(a)) != 0 {
					t.Fatalf("control: b is recognized by its proof, recorded key %q", key)
				}
				n.put(a, test.row(b))
				want := []string{}
				if test.ends {
					want = append(want, b.keyTo(a.serverPublic()))
				}
				if got := n.closed(a); a.admits(b) == test.ends || len(got) != len(want) || !slices.Equal(got, want) && test.ends {
					t.Errorf("recognized %v, closed %v, want %v", a.admits(b), got, want)
				}
				n.run(a)
				n.run(b)
				time.Sleep(20 * time.Second)
				if a.admits(b) != test.again {
					t.Errorf("recognized afterwards: %v", a.admits(b))
				}
			})
		})
	}
}

func TestListsConvergeInAnyOrder(t *testing.T) {
	for seed := range uint64(8) {
		synctest.Test(t, func(t *testing.T) {
			random := rand.New(rand.NewPCG(seed, 1))
			n := newMesh(t)
			devices := []*device{}
			for i := range 5 {
				devices = append(devices, newDevice(string(rune('a'+i))))
			}
			n.network(devices...)
			x := newDevice("x")
			rows := []row{owner.sign(x, "device-removed", 1, 2), owner.sign(x, "active", 2, 3), owner.sign(x, "member-removed", 2, 4), active(x)}
			for _, d := range devices {
				rows = append(rows, active(d), owner.sign(d, "active", 1, 2))
			}
			for _, d := range devices {
				n.give(d, active(d), active(devices[0]))
			}
			for _, r := range rows {
				n.give(devices[random.IntN(len(devices))], r)
			}
			for _, d := range devices {
				n.run(d)
			}
			for range 30 {
				pair := [2]string{devices[random.IntN(5)].id, devices[random.IntN(5)].id}
				n.set(func() { n.down[pair] = !n.down[pair] })
				time.Sleep(time.Duration(random.IntN(1500)) * time.Millisecond)
				n.give(devices[random.IntN(5)], rows[random.IntN(len(rows))])
			}
			n.set(func() { clear(n.down) })
			n.reaches("one list", 30*time.Second, func() bool {
				first := n.list(devices[0]).Digest
				return !slices.ContainsFunc(devices, func(d *device) bool { return n.list(d).Digest != first })
			})
			if !n.has(devices[2], rows[2]) || len(n.list(devices[2]).Rows) != 6 {
				t.Error("the last removal did not win everywhere")
			}
			n.reaches("every pair", 30*time.Second, everyPair(devices))
		})
	}
}

func TestOldPeerIsServedByTodaysReport(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.set(func() { n.reports, n.old["c"] = true, true })
		n.put(a, active(a), active(b), active(c))
		n.put(b)
		n.run(a)
		n.run(b)
		n.run(c)
		n.reaches("the new pair", 10*time.Second, everyPair([]*device{a, b, c}, c))
		n.reaches("every pair", 130*time.Second, everyPair([]*device{a, b, c}))
		time.Sleep(5*time.Minute - time.Since(n.began))
		if got := len(n.seen("b", "c", "roster-exchange")); got > 7 {
			t.Errorf("an old peer was asked %d times in five minutes", got)
		}
	})
}

func TestListChangesDoNotAskAnOldPeerEarlier(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.set(func() { n.old["c"] = true })
		n.put(a, active(a), active(b), active(c))
		n.put(b)
		n.run(a)
		n.run(b)
		n.run(c)
		time.Sleep(10 * time.Second)
		before := len(n.seen("a", "b", "roster-exchange"))
		for i := range 28 {
			n.put(a, active(newDevice(fmt.Sprintf("m%d", i))))
			time.Sleep(10 * time.Second)
		}
		for _, from := range []*device{a, b} {
			asked := n.seen(from.id, "c", "roster-exchange")
			for i := 1; i < len(asked); i++ {
				if asked[i]-asked[i-1] < time.Minute {
					t.Errorf("%s asked an old peer again after %v", from.id, asked[i]-asked[i-1])
				}
			}
			if len(asked) < 4 {
				t.Errorf("control: %s asked the old peer %d times", from.id, len(asked))
			}
		}
		if got := len(n.seen("a", "b", "roster-exchange")) - before; got < 28 {
			t.Errorf("control: %d exchanges with a new peer after 28 changes", got)
		}
	})
}

func TestOnlyTheVersionMakesAPeerOld(t *testing.T) {
	for name, test := range map[string]struct {
		version int
		code    string
		asked   int
	}{
		"an old peer":               {2, "PEER_UPGRADE_REQUIRED", 1},
		"a new peer that claims it": {3, "PEER_UPGRADE_REQUIRED", 7},
		"a refusal":                 {3, "ROSTER_REFUSED", 7},
		"another old error":         {2, "BAD_REQUEST", 7},
	} {
		synctest.Test(t, func(t *testing.T) {
			n, a, b, c := trio(t)
			var asked atomic.Int64
			n.set(func() {
				n.taps["c"] = func(conn net.Conn, _ *device) {
					defer conn.Close()
					line, _ := newTalk(t, conn).line()
					var r frame
					if json.Unmarshal([]byte(line), &r) != nil || r.V != 3 {
						return
					}
					asked.Add(1)
					_ = json.NewEncoder(conn).Encode(map[string]any{"v": test.version, "event": "error", "requestId": r.RequestID, "op": r.Op, "code": test.code})
				}
			})
			n.give(b, active(a), active(b), active(c))
			n.run(b)
			time.Sleep(32 * time.Second)
			if got := int(asked.Load()); got != test.asked {
				t.Errorf("%s: asked %d times, want %d", name, got, test.asked)
			}
			if b.admits(c) {
				t.Errorf("%s: recognized", name)
			}
		})
	}
}

func TestFailedAttemptsAreRepeatedAndRecover(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.give(b, active(a), active(b), active(c))
		n.give(c)
		n.run(c)
		n.set(func() { n.down[[2]string{"b", "c"}] = true })
		time.Sleep(300 * time.Millisecond)
		n.run(b)
		start := time.Since(n.began)
		time.Sleep(32 * time.Second)
		got := []int{}
		for _, at := range n.seen("b", "c", "unreached") {
			got = append(got, int((at - start).Seconds()))
		}
		if want := []int{0, 1, 3, 7, 15, 23, 31}; !slices.Equal(got, want) {
			t.Errorf("attempts at %v, want %v", got, want)
		}
		n.set(func() { clear(n.down) })
		n.reaches("recovery", 9*time.Second, func() bool { return c.admits(b) && b.admits(c) })
	})
}

func TestConnectionLostDuringTheProof(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.give(b, active(a), active(b), active(c))
		n.give(c)
		n.set(func() {
			n.taps["c"] = func(conn net.Conn, _ *device) {
				victim := newTalk(t, conn)
				line, _ := victim.line()
				var asked frame
				_ = json.Unmarshal([]byte(line), &asked)
				_ = victim.reply(asked, "roster-challenge", map[string]any{"nonce": []byte(strings.Repeat("n", 32))})
				_, _ = victim.line()
				conn.Close()
			}
		})
		n.run(b)
		time.Sleep(10 * time.Second)
		if c.admits(b) {
			t.Fatal("recognized without a finished proof")
		}
		n.set(func() { clear(n.taps) })
		n.reaches("recovery", 9*time.Second, func() bool { return c.admits(b) })
	})
}

func TestSilentPeerDelaysNobody(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n := newMesh(t)
		devices := []*device{}
		for i := range 6 {
			devices = append(devices, newDevice(string(rune('a'+i))))
		}
		n.network(devices...)
		n.set(func() { n.hang["b"], n.hang["c"], n.hang["d"] = true, true, true })
		n.give(devices[4], active(devices[0]), active(devices[4]), active(devices[5]))
		n.give(devices[5])
		n.run(devices[4])
		n.reaches("the peer that answers", time.Second, func() bool { return devices[5].admits(devices[4]) })
	})
}

func TestRowsGoOnlyToAnActivePeer(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		removal := owner.sign(c, "device-removed", 1, 2)
		n.give(b, active(a), active(b))
		n.give(c, active(b))
		n.set(func() { n.down[[2]string{"a", "c"}], n.down[[2]string{"a", "b"}] = true, true })
		n.run(b)
		time.Sleep(5 * time.Second)
		if n.has(c, active(a)) {
			t.Fatal("a peer that is not in the list was given rows")
		}
		n.give(b, removal)
		n.run(c)
		time.Sleep(10 * time.Second)
		if !n.has(c, removal) || n.has(c, active(a)) || b.admits(c) {
			t.Error("a removed peer gets its removal and nothing else")
		}
	})
}

func TestStateSurvivesARestart(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, _ := trio(t)
		n.put(a, active(a), active(b))
		n.prove(b, a, nil)
		before := n.must(a, "signed-roster-get", rosterexchange.GetParams{TailnetID: org})
		a.stop()
		info, err := os.Lstat(a.path + ".signed-roster")
		if err != nil || info.Mode().Perm() != 0600 {
			t.Fatalf("file: %v %v", info, err)
		}
		n.open(a)
		if after := n.must(a, "signed-roster-get", rosterexchange.GetParams{TailnetID: org}); string(after) != string(before) {
			t.Errorf("list after a restart:\n%s\n%s", before, after)
		}
		if !a.admits(b) {
			t.Error("the proved connection was forgotten")
		}
	})
}

func TestDamagedContentIsKeptAndNotUsed(t *testing.T) {
	n := newMesh(t)
	a, b := newDevice("a"), newDevice("b")
	n.network(a, b)
	n.put(a, active(a), active(b))
	n.prove(b, a, nil)
	a.stop()
	path := a.path + ".signed-roster"
	good, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	edit := func(change func(list map[string]any)) []byte {
		var doc map[string]any
		if json.Unmarshal(good, &doc) != nil {
			t.Fatal("control: the file is JSON")
		}
		change(doc["tailnets"].(map[string]any)[org].(map[string]any))
		data, _ := json.Marshal(doc)
		return data
	}
	for name, data := range map[string][]byte{
		"empty": {}, "cut": good[:len(good)/2], "another version": []byte(`{"schemaVersion":2,"tailnets":{}}`),
		"untrusted row":        edit(func(l map[string]any) { l["signer"] = newSigner("x").public() }),
		"no signing key":       edit(func(l map[string]any) { l["signer"] = nil }),
		"proof without a row":  edit(func(l map[string]any) { l["rows"] = l["rows"].([]any)[:1] }),
		"proof of another key": edit(func(l map[string]any) { l["proven"].([]any)[0].(map[string]any)["join"] = 2 }),
	} {
		a.write(t, string(data))
		n.open(a)
		if got := n.list(a); got.Signer != nil || len(got.Rows) != 0 || a.m.SignedRosterDamaged() {
			t.Errorf("%s: key %v, %d rows", name, got.Signer, len(got.Rows))
		}
		kept, _ := filepath.Glob(path + ".damaged-*")
		if !slices.ContainsFunc(kept, func(each string) bool {
			old, err := os.ReadFile(each)
			return err == nil && string(old) == string(data)
		}) {
			t.Errorf("%s: the content is gone", name)
		}
		n.put(a, active(a))
		if a.admits(b) {
			t.Errorf("%s: a key from a damaged file was recognized", name)
		}
		a.stop()
	}
	a.write(t, string(good))
	n.open(a)
	if !a.admits(b) {
		t.Error("control: the good file works")
	}
}

func TestLocalSubmission(t *testing.T) {
	n := newMesh(t)
	a := newDevice("a")
	n.network(a)
	wrong := active(a)
	wrong.Signature = make([]byte, 64)
	out := n.put(a, wrong, active(a), newSigner("x").sign(a, "active", 1, 9), row{Raw: []byte("{}"), Signature: []byte{}}, owner.sign(a, "active", 1, 1, func(f map[string]any) { f["org"] = "other" }))
	want := []rosterexchange.Refusal{{Index: 0, Reason: "signature"}, {Index: 2, Reason: "signer"}, {Index: 3, Reason: "invalid"}, {Index: 4, Reason: "org"}}
	if !slices.Equal(out.Refused, want) || !n.has(a, active(a)) || out.Digest != n.list(a).Digest {
		t.Errorf("refused %v", out.Refused)
	}
	many := []row{}
	for i := range 1500 {
		many = append(many, owner.sign(newDevice(fmt.Sprintf("m%04d", i)), "active", 1, 1, func(f map[string]any) { f["spaces"] = []string{strings.Repeat("s", 400)} }))
	}
	for part := range slices.Chunk(many, 300) {
		n.put(a, part...)
	}
	if got := n.list(a); len(got.Rows) != 1501 {
		t.Errorf("%d rows read back", len(got.Rows))
	}
	for name, test := range map[string]struct {
		params rosterexchange.PutParams
		code   string
	}{
		"unknown organization": {rosterexchange.PutParams{TailnetID: "nowhere", Signer: owner.public(), Rows: []row{}}, "MEMBERSHIP_NOT_INITIALIZED"},
		"bad signing key":      {rosterexchange.PutParams{TailnetID: org, Signer: "x", Rows: []row{}}, "BAD_REQUEST"},
	} {
		if _, err := n.call(a, "signed-roster-put", test.params); membership.Code(err) != test.code {
			t.Errorf("%s: %v", name, err)
		}
	}
}

func TestLongListIsExchangedInPages(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, _ := trio(t)
		n.put(a, active(a), active(b))
		n.give(b, active(a), active(b))
		rows := map[*device][]row{}
		for i := range 1200 {
			d := []*device{a, b}[i%2]
			rows[d] = append(rows[d], owner.sign(newDevice(fmt.Sprintf("m%04d", i)), "active", 1, 1, func(f map[string]any) { f["spaces"] = []string{strings.Repeat("s", 1000)} }))
		}
		for d, all := range rows {
			for part := range slices.Chunk(all, 300) {
				n.give(d, part...)
			}
		}
		n.run(b)
		n.reaches("both lists", 20*time.Second, func() bool { return n.list(a).Digest == n.list(b).Digest })
		if len(n.list(a).Rows) != 1202 {
			t.Errorf("%d rows", len(n.list(a).Rows))
		}
	})
}

func TestForgottenOrganizationLeavesNothing(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, _ := trio(t)
		n.give(b, active(a), active(b))
		n.prove(a, b, nil)
		n.must(b, "tailnet-forget", membership.ForgetParams{OperationID: "f", TailnetID: org, Left: true})
		if _, err := n.call(b, "signed-roster-get", rosterexchange.GetParams{TailnetID: org}); membership.Code(err) != "MEMBERSHIP_NOT_INITIALIZED" {
			t.Errorf("read after leaving: %v", err)
		}
		data, err := os.ReadFile(b.path + ".signed-roster")
		if err != nil || unnumbered(data) != `{"schemaVersion":1,"tailnets":{}}` || b.admits(a) {
			t.Errorf("left behind: %s %v", data, err)
		}
	})
}

func (d *device) spoil(t *testing.T, paths ...string) {
	t.Helper()
	for _, path := range paths {
		if err := os.WriteFile(path, []byte("{"), 0600); err != nil {
			t.Fatal(err)
		}
	}
}

func TestUnreadableListAdmitsNobody(t *testing.T) {
	for name, check := range map[string]func(*testing.T, *mesh, []*device){
		"the managing device is off": func(t *testing.T, n *mesh, all []*device) {
			b := all[1]
			n.set(func() { n.down[[2]string{"a", "b"}] = true })
			b.stop()
			b.spoil(t, b.lists()...)
			n.open(b)
			n.run(b)
			for range 10 {
				time.Sleep(time.Minute)
				n.refuses(b, all[2:]...)
			}
		},
		"right after a start": func(t *testing.T, n *mesh, all []*device) {
			b := all[1]
			b.stop()
			b.spoil(t, b.lists()...)
			n.open(b)
			n.refuses(b, all[2:]...)
		},
		"the lease lasts": func(t *testing.T, n *mesh, all []*device) {
			b := all[1]
			b.stop()
			b.spoil(t, b.lists()...)
			n.open(b)
			n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
			n.refuses(b, all[2:]...)
		},
		"the lease lasts and a write fails": func(t *testing.T, n *mesh, all []*device) {
			b, dir := all[1], filepath.Dir(all[1].path)
			b.spoil(t, b.lists()...)
			if err := os.Chmod(dir, 0500); err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { _ = os.Chmod(dir, 0700) })
			if _, err := n.call(b, "tailnet-forget", membership.ForgetParams{OperationID: "f", TailnetID: org, Left: true}); membership.Code(err) != "MEMBERSHIP_STORE_INVALID" {
				t.Fatalf("control: the write fails: %v", err)
			}
			n.refuses(b, all[2:]...)
		},
	} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, all := learned(t)
				check(t, n, all)
			})
		})
	}
}

func TestLostListComesBackWithTheManagingDevice(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := learned(t)
		a, b, c := all[0], all[1], all[2]
		n.set(func() { n.down[[2]string{"a", "b"}] = true })
		b.stop()
		b.spoil(t, b.lists()...)
		n.open(b)
		n.run(a)
		n.run(b)
		time.Sleep(20 * time.Minute)
		n.refuses(b, all[2:]...)
		n.set(func() { clear(n.down) })
		n.reaches("the list", 45*time.Second, func() bool { return !b.m.SignedRosterDamaged() && n.has(b, removal(c)) })
		n.reaches("the managing device", 15*time.Second, func() bool { return b.admits(a) })
		n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
		n.refuses(b, c)
		if !b.admits(all[3]) {
			t.Error("a device in use stayed refused")
		}
	})
}

func TestOneDamagedCopyIsReplaced(t *testing.T) {
	for i, name := range []string{"the copy", "the file"} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, all := learned(t)
				a, b, c, d := all[0], all[1], all[2], all[3]
				n.prove(a, b, nil)
				b.stop()
				b.spoil(t, b.lists()[i])
				n.set(func() { n.down[[2]string{"a", "b"}] = true })
				n.open(b)
				if b.m.SignedRosterDamaged() || !n.has(b, removal(c)) || !n.believes(b, owner) {
					t.Fatal("the good one was not used")
				}
				n.set(func() { clear(n.down) })
				n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
				n.refuses(b, c)
				if !b.admits(a) || !b.admits(d) {
					t.Error("a device in use was refused")
				}
				first, err := os.ReadFile(b.lists()[0])
				second, other := os.ReadFile(b.lists()[1])
				if err != nil || other != nil || string(first) != string(second) {
					t.Errorf("not two equal copies: %v %v", err, other)
				}
				kept, _ := filepath.Glob(b.lists()[1] + ".damaged-*")
				if len(kept) != 1 {
					t.Fatalf("kept %v", kept)
				}
				if data, _ := os.ReadFile(kept[0]); string(data) != "{" {
					t.Errorf("the damaged content changed: %s", data)
				}
			})
		})
	}
}

func TestRemovedDeviceCannotRefillALostList(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := learned(t)
		b, c := all[1], all[2]
		b.stop()
		b.spoil(t, b.lists()...)
		n.open(b)
		n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
		own := active(c)
		if _, line := n.prove(c, b, &own); line != refusal {
			t.Errorf("a removed device got %s", line)
		}
		if _, line := n.prove(all[3], b, nil); line != refusal {
			t.Errorf("a device that does not manage got %s", line)
		}
		n.refuses(b, c, all[3])
		if s := n.status(b); s.MemberReady || s.Code == nil || *s.Code != "ROSTER_DAMAGED" {
			t.Errorf("status %+v", s)
		}
	})
}

func TestLostListIsAskedForSlowly(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := learned(t)
		b, d := all[1], all[3]
		b.stop()
		b.spoil(t, b.lists()...)
		n.away()
		n.open(b)
		n.run(b)
		n.run(d)
		time.Sleep(time.Hour)
		if tries := len(n.seen("b", "a", "unreached")) - len(n.seen("d", "a", "unreached")); tries < 100 || tries > 150 {
			t.Errorf("%d attempts in an hour beside the ones for the member list", tries)
		}
	})
}

func TestLostListAndAnOldManagingDevice(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := reported(t)
		b, c := all[1], all[2]
		n.set(func() { n.old["a"] = true })
		b.stop()
		b.spoil(t, b.lists()...)
		n.open(b)
		n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
		n.refuses(b, c)
		n.run(b)
		n.reaches("the lease decides again", 10*time.Second, func() bool { return b.admits(c) })
	})
}

func TestManagingDeviceWorksWithoutItsList(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := reported(t)
		a, b := all[0], all[1]
		n.put(a, active(a), active(b))
		a.stop()
		a.spoil(t, a.lists()...)
		n.open(a)
		if !a.admits(b) || a.m.SignedRosterDamaged() {
			t.Errorf("admits %v, damaged %v", a.admits(b), a.m.SignedRosterDamaged())
		}
		n.put(a, active(a), active(b))
	})
}

func number(t *testing.T, path string) float64 {
	t.Helper()
	var doc map[string]any
	data, err := os.ReadFile(path)
	if err != nil || json.Unmarshal(data, &doc) != nil {
		t.Fatalf("%s: %v", path, err)
	}
	got, _ := doc["number"].(float64)
	return got
}

func TestStopBetweenTheTwoWrites(t *testing.T) {
	for name, c := range map[string]struct {
		change  func(n *mesh, b *device)
		removed bool
		key     *signer
	}{
		"a removal": {func(n *mesh, b *device) { n.give(b, removal(n.devices["c"])) }, true, &owner},
		"a new key": {func(n *mesh, b *device) {
			n.give(b, removal(n.devices["c"]))
			n.push(n.devices["a"], b, []row{declare(owner, second)})
		}, true, &second},
		"the key is given up": {func(n *mesh, b *device) { n.repin(b, n.devices["c"]) }, false, nil},
		"forgotten": {func(n *mesh, b *device) {
			n.must(b, "tailnet-forget", membership.ForgetParams{OperationID: "f", TailnetID: org, Left: true})
		}, false, nil},
	} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, _, b, peer := pair(t)
				n.restart(b)
				before, err := os.ReadFile(b.lists()[1])
				if err != nil {
					t.Fatal(err)
				}
				c.change(n, b)
				b.stop()
				if err := os.WriteFile(b.lists()[1], before, 0600); err != nil {
					t.Fatal(err)
				}
				n.open(b)
				first, _ := os.ReadFile(b.lists()[0])
				other, _ := os.ReadFile(b.lists()[1])
				if string(first) != string(other) || b.m.SignedRosterDamaged() {
					t.Error("the two were not made equal")
				}
				if name == "forgotten" {
					if unnumbered(first) != `{"schemaVersion":1,"tailnets":{}}` {
						t.Errorf("the forgotten organization is back: %s", first)
					}
					return
				}
				got := n.list(b)
				if (c.key == nil) != (got.Signer == nil) || c.key != nil && *got.Signer != c.key.public() {
					t.Errorf("key %v", got.Signer)
				}
				if n.has(b, removal(peer)) != c.removed {
					t.Errorf("the removal is there: %v", !c.removed)
				}
			})
		})
	}
}

func TestTwoContentsThatCannotBeOrderedAreNotUsed(t *testing.T) {
	for name, edit := range map[string]func(string) string{
		"the same number": func(data string) string { return strings.Replace(data, `"proven":[]`, `"proven":[],"refused":true`, 1) },
		"one without a number": func(data string) string {
			return strings.Replace(unnumbered([]byte(data)), `"proven":[]`, `"proven":[],"refused":true`, 1)
		},
		"another key without a declaration": func(data string) string {
			data = unnumbered([]byte(data))
			return strings.Replace(strings.Replace(data, `"tailnets"`, `"number":9007199254740000,"tailnets"`, 1), owner.public(), newSigner("x").public(), 1)
		},
	} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, _, b, c := pair(t)
				b.stop()
				b.write(t, `{"schemaVersion":1,"number":5,"tailnets":{"root":{"signer":"`+owner.public()+`","older":[],"changes":[],"offered":null,"rows":[],"proven":[]}}}`)
				data, _ := os.ReadFile(b.lists()[0])
				if err := os.WriteFile(b.lists()[0], []byte(edit(string(data))), 0600); err != nil {
					t.Fatal(err)
				}
				n.open(b)
				n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
				if !b.m.SignedRosterDamaged() {
					t.Error("one of the two was picked")
				}
				n.refuses(b, c)
				if kept, _ := filepath.Glob(b.lists()[1] + ".damaged-*"); len(kept) != 2 {
					t.Errorf("kept %v", kept)
				}
			})
		})
	}
}

func TestNumberGrowsAndEnds(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, _, b, c := pair(t)
		n.restart(b)
		before := number(t, b.lists()[1])
		n.give(b, removal(c))
		grown := number(t, b.lists()[1])
		if before == 0 || grown <= before || number(t, b.lists()[0]) != grown {
			t.Errorf("numbers %v and %v", before, grown)
		}
		b.stop()
		b.spoil(t, b.lists()...)
		time.Sleep(time.Second)
		n.open(b)
		if again := number(t, b.lists()[1]); again <= grown {
			t.Errorf("after a lost list %v, before %v", again, grown)
		}
		b.stop()
		b.write(t, `{"schemaVersion":1,"number":9007199254740991,"tailnets":{}}`)
		n.open(b)
		if _, err := n.call(b, "signed-roster-put", rosterexchange.PutParams{TailnetID: org, Rows: []row{}}); membership.Code(err) != "MEMBERSHIP_STORE_INVALID" {
			t.Errorf("a write after the last number: %v", err)
		}
	})
}

func TestStopWhileRecovering(t *testing.T) {
	for i, name := range []string{"before the copy", "before the file"} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, all := learned(t)
				b, c := all[1], all[2]
				b.stop()
				b.spoil(t, b.lists()...)
				if i == 1 {
					n.open(b)
					b.stop()
					b.spoil(t, b.lists()[1])
				} else if err := os.Remove(b.lists()[0]); err != nil {
					t.Fatal(err)
				}
				n.open(b)
				n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
				if !b.m.SignedRosterDamaged() {
					t.Error("taken for a device that never had a list")
				}
				n.refuses(b, c)
			})
		})
	}
}

func TestStopWhileTheFirstKeyArrives(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, _ := trio(t)
		n.put(a, active(a), active(b))
		n.put(b)
		empty, err := os.ReadFile(b.lists()[1])
		if err != nil {
			t.Fatal(err)
		}
		n.run(b)
		n.reaches("the first key", 10*time.Second, func() bool { return n.believes(b, owner) })
		b.stop()
		if err := os.WriteFile(b.lists()[1], empty, 0600); err != nil {
			t.Fatal(err)
		}
		n.away()
		n.open(b)
		if b.m.SignedRosterDamaged() || !n.believes(b, owner) || !n.has(b, active(b)) {
			t.Error("the first key is gone")
		}
	})
}

func TestStopWhileReplacingOneCopy(t *testing.T) {
	for i, name := range []string{"the copy", "the file"} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, all := learned(t)
				b, c := all[1], all[2]
				b.stop()
				bad, good := b.lists()[i], b.lists()[1-i]
				before, err := os.Stat(good)
				if err != nil {
					t.Fatal(err)
				}
				content, _ := os.ReadFile(good)
				whole := func(step string) {
					n.open(b)
					after, err := os.Stat(good)
					if err != nil || !os.SameFile(before, after) {
						t.Errorf("%s: the only good one was written again: %v", step, err)
					}
					if data, _ := os.ReadFile(bad); string(data) != string(content) || b.m.SignedRosterDamaged() || !n.has(b, removal(c)) {
						t.Errorf("%s: not replaced: %s", step, data)
					}
					b.stop()
				}
				b.spoil(t, bad)
				whole("nothing done yet")
				b.spoil(t, bad)
				whole("the damaged content is already stored")
				if os.WriteFile(filepath.Join(filepath.Dir(bad), ".membership-half"), content[:len(content)/2], 0600) != nil || os.Remove(bad) != nil {
					t.Fatal("no obstacle")
				}
				whole("half written")
			})
		})
	}
}

func TestFailedCopyChangesNothing(t *testing.T) {
	n := newMesh(t)
	a, b := newDevice("a"), newDevice("b")
	n.network(a, b)
	n.put(a, active(a), active(b))
	dir := filepath.Dir(a.path)
	t.Cleanup(func() { _ = os.Chmod(dir, 0700) })
	if err := os.Chmod(dir, 0500); err != nil {
		t.Fatal(err)
	}
	if err := n.submit(a, owner, nil, removal(b)); membership.Code(err) != "MEMBERSHIP_STORE_INVALID" || n.has(a, removal(b)) {
		t.Errorf("%v, the removal counts: %v", err, n.has(a, removal(b)))
	}
	if err := os.Chmod(dir, 0700); err != nil {
		t.Fatal(err)
	}
	n.restart(a)
	if n.has(a, removal(b)) {
		t.Error("the removal was stored")
	}
}

func TestPrimaryIsWrittenBeforeTheNextUpdate(t *testing.T) {
	n := newMesh(t)
	a, b := newDevice("a"), newDevice("b")
	n.network(a, b)
	n.put(a, active(a), active(b))
	path := a.lists()[1]
	if os.Remove(path) != nil || os.Mkdir(path, 0700) != nil || os.WriteFile(filepath.Join(path, "x"), nil, 0600) != nil {
		t.Fatal("no obstacle")
	}
	if err := n.submit(a, owner, nil, removal(b)); membership.Code(err) != "MEMBERSHIP_STORE_INVALID" || !n.has(a, removal(b)) {
		t.Errorf("%v, the removal counts: %v", err, n.has(a, removal(b)))
	}
	n.put(a, owner.sign(a, "active", 1, 2))
	first, _ := os.ReadFile(a.lists()[0])
	other, err := os.ReadFile(path)
	if err != nil || string(first) != string(other) {
		t.Errorf("not two equal copies: %v", err)
	}
	n.restart(a)
	if !n.has(a, removal(b)) || !n.has(a, owner.sign(a, "active", 1, 2)) {
		t.Error("an update is gone")
	}
}
