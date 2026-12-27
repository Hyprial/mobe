// The schedule, the exchange of lists between running stores, and the file.
package rostertest

import (
	"encoding/json"
	"fmt"
	"math/rand/v2"
	"net"
	"os"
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

func TestDamagedFileIsAnErrorAndStays(t *testing.T) {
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
		if err := os.WriteFile(path, data, 0600); err != nil {
			t.Fatal(err)
		}
		n.open(a)
		_, read := n.call(a, "signed-roster-get", rosterexchange.GetParams{TailnetID: org})
		_, write := n.call(a, "signed-roster-put", rosterexchange.PutParams{TailnetID: org, Signer: owner.public(), Rows: []row{active(a)}})
		after, _ := os.ReadFile(path)
		if membership.Code(read) != "MEMBERSHIP_STORE_INVALID" || membership.Code(write) != "MEMBERSHIP_STORE_INVALID" || !a.m.SignedRosterDamaged() || string(after) != string(data) {
			t.Errorf("%s: read %v, write %v", name, read, write)
		}
		if a.admits(b) {
			t.Errorf("%s: a key from a damaged file was recognized", name)
		}
		a.stop()
	}
	if err := os.WriteFile(path, good, 0600); err != nil {
		t.Fatal(err)
	}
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
		if err != nil || string(data) != `{"schemaVersion":1,"tailnets":{}}` || b.admits(a) {
			t.Errorf("left behind: %s %v", data, err)
		}
	})
}
