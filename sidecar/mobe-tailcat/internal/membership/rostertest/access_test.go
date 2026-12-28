// Who gets what on the accepting side, which proofs count, and which data connections are
// admitted.
//
// reported makes four devices whose connection keys are all in the member lists, so today's
// rule admits every pair while the lease lasts. learned gives b a list in which c is
// removed. The member list still has c as active, as it is until the managing device
// answers again.
package rostertest

import (
	"encoding/json"
	"maps"
	"net"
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

const refusal = `{"v":3,"event":"error","requestId":"q","op":"roster-exchange","code":"ROSTER_REFUSED"}` + "\n"

func trio(t *testing.T) (*mesh, *device, *device, *device) {
	n := newMesh(t)
	a, b, c := newDevice("a"), newDevice("b"), newDevice("c")
	n.network(a, b, c)
	return n, a, b, c
}

func TestActiveDeviceGetsTheWholeListAndAddresses(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.put(a, active(a), active(b), owner.sign(c, "device-removed", 1, 2))
		talk, line := n.prove(b, a, nil)
		if !strings.Contains(line, `"roster-digest"`) || !strings.Contains(line, n.list(a).Digest) {
			t.Fatalf("active device: %s", line)
		}
		talk.send("roster-pull", map[string]any{"after": ""})
		var page struct {
			Rows      []row
			Addresses map[string]string
			Next      string
		}
		if err := json.Unmarshal(talk.read().Data, &page); err != nil || len(page.Rows) != 3 || page.Next != "" {
			t.Fatalf("page: %v %d %q", err, len(page.Rows), page.Next)
		}
		if want := map[string]string{"a": a.address, "b": b.address}; !maps.Equal(page.Addresses, want) {
			t.Errorf("addresses %v", page.Addresses)
		}
		if !a.admits(b) || a.admits(c) {
			t.Error("only the device that proved its connection is admitted")
		}

		n.put(a, owner.sign(b, "device-removed", 1, 2))
		if line, err := talk.line(); err == nil {
			t.Errorf("a device removed during the exchange got %s", line)
		}
	})
}

func TestBadRowsFromAPeerAreLeftOut(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.put(a, active(a), active(b))
		talk, _ := n.prove(b, a, nil)
		forged, foreign := active(newDevice("f")), newSigner("stranger").sign(newDevice("g"), "active", 1, 1)
		forged.Signature = make([]byte, 64)
		talk.send("roster-push", map[string]any{"rows": []row{forged, foreign, active(c)}, "addresses": map[string]string{}, "next": "", "changes": []row{}})
		if got := talk.read(); got.Event != "roster-accepted" || !n.has(a, active(c)) || len(n.list(a).Rows) != 3 {
			t.Errorf("%s, %d rows", got.Event, len(n.list(a).Rows))
		}
		late := active(newDevice("late"))
		go func() {
			_ = json.NewEncoder(talk.conn).Encode(map[string]any{"v": 3, "op": "roster-push", "requestId": "q",
				"params": map[string]any{"rows": []row{late}, "addresses": map[string]string{}, "next": strings.Repeat("x", 1<<20), "changes": []row{}}})
		}()
		if line, _ := talk.line(); strings.Contains(line, "roster-accepted") || n.has(a, late) {
			t.Errorf("a frame over the limit was accepted: %.100s", line)
		}
	})
}

func TestRemovedDeviceGetsOnlyItsOwnRow(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		removal := owner.sign(b, "member-removed", 2, 5)
		n.put(a, active(a), active(c), removal)
		before := n.list(a).Digest
		older := active(b)
		for name, own := range map[string]*row{"no row": nil, "an active row of an earlier join": &older} {
			talk, line := n.prove(b, a, own)
			var got struct {
				Event string
				Data  struct{ Row row }
			}
			if json.Unmarshal([]byte(line), &got) != nil || got.Event != "roster-removed" || string(got.Data.Row.Raw) != string(removal.Raw) {
				t.Errorf("%s: %s", name, line)
			}
			if strings.Contains(line, a.address) || strings.Contains(line, "digest") {
				t.Errorf("%s: more than the row: %s", name, line)
			}
			if _, err := talk.line(); err == nil {
				t.Errorf("%s: the connection stayed open", name)
			}
		}
		talk := n.talk(a, c.keyTo(a.serverPublic()))
		talk.send("roster-exchange", hello("b", &older))
		talk.read()
		talk.send("roster-proof", map[string]any{"answer": make([]byte, 32)})
		if line, _ := talk.line(); line != refusal {
			t.Errorf("without a proof the removal was shown: %s", line)
		}
		if a.admits(b) || n.list(a).Digest != before {
			t.Error("a removed device was admitted or changed the list")
		}
	})
}

func TestMemberListDecidesOverAnActiveRow(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		spare := newDevice("c")
		n.put(a, active(a), active(b), active(spare))
		before := n.list(a).Digest
		renewed := owner.sign(spare, "active", 2, 2)
		if _, line := n.prove(spare, a, &renewed); line != refusal {
			t.Errorf("active in the member list with other keys: %s", line)
		}
		reads, _ := n.prove(b, a, nil)
		gives, _ := n.prove(b, a, nil)
		if got := reads.pull(); got != "roster-page" {
			t.Fatalf("control: an active member got %q", got)
		}
		n.must(a, "member-revoke", membership.RevokeParams{OperationID: "x", TailnetID: org, DeviceIDs: []string{"b"}, ExpectedRevision: 1, Confirmed: true, Reason: "test"})
		if got := reads.pull(); got == "roster-page" {
			t.Error("a member that was removed during the exchange got a page")
		}
		late := active(newDevice("late"))
		gives.send("roster-push", map[string]any{"rows": []row{late}, "addresses": map[string]string{}, "next": "", "changes": []row{}})
		if line, _ := gives.line(); line != refusal {
			t.Errorf("rows from a removed member: %s", line)
		}
		again := owner.sign(b, "active", 2, 2)
		for name, own := range map[string]*row{"its row": nil, "a newer row": &again} {
			if _, line := n.prove(b, a, own); line != refusal {
				t.Errorf("removed in the member list, %s: %s", name, line)
			}
		}
		if n.list(a).Digest != before {
			t.Error("a refused device changed the list")
		}
		n.put(a, owner.sign(b, "device-removed", 1, 3))
		if _, line := n.prove(b, a, nil); !strings.Contains(line, "roster-removed") {
			t.Errorf("control: removed in both lists: %s", line)
		}
		if a.admits(b) || a.admits(c) || a.admits(spare) {
			t.Error("a refused device was admitted")
		}
	})
}

func TestClaimingToBeTheAcceptingDeviceIsRefused(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, _ := trio(t)
		n.put(a, active(a), active(b))
		before := n.list(a).Digest
		double := newDevice("a")
		newer := owner.sign(double, "active", 2, 2)
		for name, test := range map[string]struct {
			as  *device
			own *row
		}{"the same keys": {a, nil}, "other keys": {double, &newer}} {
			connection := test.as.keyTo(a.serverPublic())
			talk := n.talk(a, connection)
			talk.send("roster-exchange", hello("a", test.own))
			nonce := nonceOf(t, talk.read())
			talk.send("roster-proof", map[string]any{"answer": answerNaming(t, test.as, a, nonce, connection)})
			if line, _ := talk.line(); line != refusal || n.list(a).Digest != before {
				t.Errorf("%s: %s", name, line)
			}
		}
	})
}

func TestUnknownDeviceGetsOneRefusal(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.put(a, active(a), active(c))
		before := n.list(a).Digest
		others, removal, forged, foreign := active(c), owner.sign(b, "device-removed", 1, 1), active(b), newSigner("stranger").sign(b, "active", 1, 1)
		forged.Signature = slices.Clone(forged.Signature)
		forged.Signature[0] ^= 1
		elsewhere := owner.sign(b, "active", 1, 1, func(f map[string]any) { f["org"] = "other" })
		for name, own := range map[string]*row{
			"asks without a row": nil, "another device's row": &others, "its removed row": &removal,
			"a wrong signature": &forged, "an untrusted signer": &foreign, "another organization": &elsewhere,
		} {
			if _, line := n.prove(b, a, own); line != refusal {
				t.Errorf("%s: %s", name, line)
			}
		}
		for name, ask := range map[string]map[string]any{
			"a device in the list": hello("c", nil), "an unknown organization": {"tailnetId": "nowhere", "deviceId": "b"},
		} {
			talk := n.talk(a, b.keyTo(a.serverPublic()))
			talk.send("roster-exchange", ask)
			nonceOf(t, talk.read())
			talk.send("roster-proof", map[string]any{"answer": make([]byte, 32)})
			if line, _ := talk.line(); line != refusal {
				t.Errorf("%s: %s", name, line)
			}
		}
		talk := n.talk(a, b.keyTo(a.serverPublic()))
		talk.send("roster-pull", map[string]any{"after": ""})
		if line, _ := talk.line(); line != refusal {
			t.Errorf("a list before the proof: %s", line)
		}
		if n.list(a).Digest != before || a.admits(b) {
			t.Error("a refused device changed the list or was admitted")
		}
		own := active(b)
		if _, line := n.prove(b, a, &own); !strings.Contains(line, "roster-digest") || !n.has(a, own) || !a.admits(b) {
			t.Errorf("control: its valid row and a proof: %s", line)
		}
	})
}

func TestAnswerCountsOnceForOneConnection(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.put(a, active(a), active(b), active(c))
		n.give(b, active(a), active(b), active(c))
		try := func(name string, to *device, peer, claimed string, respond func([32]byte) []byte) {
			t.Helper()
			talk := n.talk(to, peer)
			talk.send("roster-exchange", hello(claimed, nil))
			nonce := nonceOf(t, talk.read())
			go func() {
				_ = json.NewEncoder(talk.conn).Encode(map[string]any{"v": 3, "op": "roster-proof", "requestId": "q",
					"params": map[string]any{"answer": respond(nonce)}})
			}()
			time.Sleep(12 * time.Second)
			if line, _ := talk.line(); line != refusal {
				t.Errorf("%s: %s", name, line)
			}
			if a.admits(b) || a.admits(c) || b.admits(a) || a.m.Admits(peer) {
				t.Errorf("%s: a key was recognized", name)
			}
		}
		toA := b.keyTo(a.serverPublic())
		first := n.talk(a, toA)
		first.send("roster-exchange", hello("b", nil))
		old := answer(t, b, a, nonceOf(t, first.read()))
		first.conn.Close()
		try("an old answer", a, toA, "b", func([32]byte) []byte { return old })
		try("an answer on another connection", a, c.keyTo(a.serverPublic()), "b", func(nonce [32]byte) []byte { return answer(t, b, a, nonce) })
		try("the answer of the other direction", a, toA, "b", func(nonce [32]byte) []byte { return answer(t, a, b, nonce) })
		try("another device's private key", a, c.keyTo(a.serverPublic()), "b", func(nonce [32]byte) []byte { return answer(t, c, a, nonce) })
		try("an answer for a third device", a, toA, "b", func(nonce [32]byte) []byte { return answer(t, b, c, nonce) })
		other := newDevice("b")
		try("keys that are not in the row", a, other.keyTo(a.serverPublic()), "b", func(nonce [32]byte) []byte { return answer(t, other, a, nonce) })
		try("too late", a, toA, "b", func(nonce [32]byte) []byte {
			time.Sleep(11 * time.Second)
			return answer(t, b, a, nonce)
		})
		if _, line := n.prove(b, a, nil); !strings.Contains(line, "roster-digest") || !a.admits(b) || b.admits(a) {
			t.Errorf("control: %s", line)
		}
	})
}

func TestThirdDeviceCannotPassTheQuestionOn(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.put(a, active(a), active(b), active(c))
		n.give(b, active(a), active(b), active(c))
		results := make(chan string, 16)
		n.set(func() {
			n.down[[2]string{"b", "a"}] = true
			n.taps["c"] = func(conn net.Conn, from *device) {
				defer conn.Close()
				victim := newTalk(t, conn)
				line, err := victim.line()
				var asked frame
				if err != nil || json.Unmarshal([]byte(line), &asked) != nil || asked.V != 3 {
					return
				}
				target := n.talk(a, c.keyTo(a.serverPublic()))
				target.send("roster-exchange", hello(from.id, nil))
				question := target.read()
				if victim.reply(asked, question.Event, question.Data) != nil {
					return
				}
				line, err = victim.line()
				var answered frame
				if err != nil || json.Unmarshal([]byte(line), &answered) != nil {
					results <- "not answered"
					return
				}
				target.send(answered.Op, answered.Params)
				line, _ = target.line()
				results <- line
			}
		})
		n.run(b)
		if line := <-results; line != refusal {
			t.Errorf("a passed-on answer: %s", line)
		}
		if a.admits(b) || a.admits(c) || a.m.Admits(c.keyTo(a.serverPublic())) {
			t.Error("a passed-on answer made a key known")
		}
	})
}

func TestDeviceAnswersNothingThatNamesAConnection(t *testing.T) {
	for name, extra := range map[string]map[string]any{
		"control":                   {},
		"another device's key":      {"connectionPublic": newDevice("x").masterPublic()},
		"another accepting device":  {"deviceId": "a"},
		"another accepting address": {"serverPublic": newDevice("x").serverPublic()},
	} {
		synctest.Test(t, func(t *testing.T) {
			n, a, b, c := trio(t)
			answered := make(chan bool, 16)
			n.set(func() {
				n.taps["c"] = func(conn net.Conn, _ *device) {
					defer conn.Close()
					victim := newTalk(t, conn)
					line, err := victim.line()
					var asked frame
					if err != nil || json.Unmarshal([]byte(line), &asked) != nil || asked.V != 3 {
						return
					}
					data := map[string]any{"nonce": []byte(strings.Repeat("n", 32))}
					maps.Copy(data, extra)
					_ = victim.reply(asked, "roster-challenge", data)
					_, err = victim.line()
					answered <- err == nil
				}
			})
			n.give(b, active(a), active(b), active(c))
			n.run(b)
			if got := <-answered; got != (len(extra) == 0) {
				t.Errorf("%s: answered %v", name, got)
			}
		})
	}
}

func TestKeyOfAnotherDeviceIsNotRecorded(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.set(func() { n.reports = true })
		n.put(a, active(a), active(b), active(c))
		n.must(b, "member-announce", membership.AnnounceParams{OperationID: "b", TailnetID: org, Address: b.address, ClientPublicByServer: map[string]string{}})
		if !a.admits(b) {
			t.Fatal("control: a reported key is recognized as before")
		}
		shared := b.keyTo(a.serverPublic())
		talk := n.talk(a, shared)
		talk.send("roster-exchange", hello("c", nil))
		nonce := nonceOf(t, talk.read())
		talk.send("roster-proof", map[string]any{"answer": answerNaming(t, c, a, nonce, shared)})
		if line, _ := talk.line(); line != refusal {
			t.Errorf("a key that belongs to another member was recorded: %s", line)
		}
	})
}

func TestTodaysChecksStay(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		stranger := newDevice("d")
		n.give(b, active(a), active(b), active(c), active(stranger))
		n.prove(c, b, nil)
		n.prove(stranger, b, nil)
		if !b.admits(c) {
			t.Fatal("control: proved, member row active, lease current")
		}
		if b.admits(stranger) {
			t.Error("a device without a member row was admitted")
		}
		time.Sleep(membership.Lease + time.Second)
		if !b.admits(c) {
			t.Error("a listed and proved device was refused without a lease")
		}
		n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
		if !b.admits(c) {
			t.Error("control: admitted again with a new lease")
		}
		n.must(a, "member-revoke", membership.RevokeParams{OperationID: "x", TailnetID: org, DeviceIDs: []string{"c"}, ExpectedRevision: 1, Confirmed: true, Reason: "test"})
		n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
		if b.admits(c) {
			t.Error("a member that was revoked today's way was admitted")
		}
	})
}

func TestReportedKeyDecidesOverAProvedOne(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.set(func() { n.reports = true })
		n.put(a, active(a), active(b), active(c))
		n.must(b, "member-announce", membership.AnnounceParams{OperationID: "b", TailnetID: org, Address: b.address, ClientPublicByServer: map[string]string{}})
		second := newDevice("spare").keyTo(a.serverPublic())
		talk := n.talk(a, second)
		talk.send("roster-exchange", hello("b", nil))
		talk.send("roster-proof", map[string]any{"answer": answerNaming(t, b, a, nonceOf(t, talk.read()), second)})
		if line, _ := talk.line(); !strings.Contains(line, "roster-digest") {
			t.Fatalf("control: the exchange with the second key: %s", line)
		}
		if a.m.Admits(second) || !a.admits(b) {
			t.Error("a second connection key was admitted beside the reported one")
		}
	})
}

func reported(t *testing.T) (*mesh, []*device) {
	t.Helper()
	n, all := quartet(t)
	n.recordAll()
	return n, all
}

func removal(d *device) row { return owner.sign(d, "device-removed", 1, 2) }

func learned(t *testing.T) (*mesh, []*device) {
	t.Helper()
	n, all := reported(t)
	a, b, c, d := all[0], all[1], all[2], all[3]
	if !b.admits(c) || !b.m.AllowsAddress(c.address) || !b.admits(d) {
		t.Fatal("control: the member list alone admits both")
	}
	n.put(a, active(a), active(b), removal(c), active(d))
	n.give(b, active(a), active(b), removal(c), active(d))
	return n, all
}

func (n *mesh) refuses(from *device, peers ...*device) {
	n.t.Helper()
	for _, peer := range peers {
		if from.admits(peer) || from.m.AllowsAddress(peer.address) {
			n.t.Errorf("%s and %s: in %v, out %v", from.id, peer.id, from.admits(peer), from.m.AllowsAddress(peer.address))
		}
	}
}

func TestWithoutAListTheLeaseDecides(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := reported(t)
		b, c := all[1], all[2]
		if !b.admits(c) || !b.m.AllowsAddress(c.address) {
			t.Error("refused with a current lease")
		}
		time.Sleep(membership.Lease + time.Second)
		n.refuses(b, c)
		n.restart(b)
		n.refuses(b, c)
		n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
		if !b.admits(c) || !b.m.AllowsAddress(c.address) {
			t.Error("refused with a new lease")
		}
	})
}

func (n *mesh) status(d *device) membership.TailnetStatus {
	n.t.Helper()
	var all membership.Status
	if err := json.Unmarshal(n.must(d, "membership-status", map[string]any{"tailnetId": org}), &all); err != nil || len(all.Tailnets) != 1 {
		n.t.Fatalf("status of %s: %v", d.id, err)
	}
	return all.Tailnets[0]
}

func (n *mesh) away() {
	n.set(func() {
		for _, id := range n.order[1:] {
			n.down[[2]string{"a", id}] = true
		}
	})
}

func (n *mesh) meet(b, c *device) {
	n.t.Helper()
	n.prove(c, b, nil)
	n.prove(b, c, nil)
}

func pair(t *testing.T) (*mesh, *device, *device, *device) {
	t.Helper()
	n, a, b, c := trio(t)
	n.put(a, active(a), active(b), active(c))
	for _, d := range []*device{b, c} {
		n.give(d, active(a), active(b), active(c))
	}
	return n, a, b, c
}

func (n *mesh) connected(b, c *device) {
	n.t.Helper()
	for _, each := range [][2]*device{{b, c}, {c, b}} {
		if !each[0].admits(each[1]) || !each[0].m.AllowsAddress(each[1].address) {
			n.t.Errorf("%s refuses %s: in %v, out %v", each[0].id, each[1].id, each[0].admits(each[1]), each[0].m.AllowsAddress(each[1].address))
		}
	}
}

func TestListedDevicesNeedNoManagingDevice(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, _, b, c := pair(t)
		n.run(b)
		n.run(c)
		n.away()
		n.reaches("both proofs", 10*time.Second, func() bool { return b.admits(c) && c.admits(b) })
		time.Sleep(10 * time.Minute)
		n.connected(b, c)
		if s := n.status(b); s.MemberReady || !slices.Equal(s.Listed, []string{"c"}) || s.Code == nil {
			t.Errorf("status %+v", s)
		}
		if !b.m.Readiness().Member {
			t.Error("not ready although a device can be reached")
		}
		for _, d := range []*device{b, c} {
			n.restart(d)
			n.run(d)
		}
		n.connected(b, c)
		time.Sleep(10 * time.Minute)
		n.connected(b, c)
		n.refuses(b, n.devices["a"])
	})
}

func TestRemovedInTheListIsRefusedWhateverTheLeaseSays(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := learned(t)
		b, c, d := all[1], all[2], all[3]
		if s := n.status(b); !s.MemberReady || !slices.Equal(s.Removed, []string{"c"}) {
			t.Errorf("status %+v", s)
		}
		n.refuses(b, c)
		if !b.admits(d) {
			t.Error("control: another device is admitted by the lease")
		}
		n.manage("a", "d")
		n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
		n.refuses(b, c)
		n.restart(b)
		n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
		n.refuses(b, c)
	})
}

func TestRemovedDeviceAdmitsNobody(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := reported(t)
		a, b, c, d := all[0], all[1], all[2], all[3]
		n.put(a, active(a), active(b), removal(c), active(d))
		n.give(c, active(a), active(b), removal(c), active(d))
		n.refuses(c, b, d)
		if s := n.status(c); s.MemberReady || s.Code == nil || *s.Code != "MEMBER_REVOKED" {
			t.Errorf("status %+v", s)
		}
	})
}

func TestActiveButNotProvedUsesTheLease(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := reported(t)
		a, b, c, d := all[0], all[1], all[2], all[3]
		n.put(a, active(a), active(b), active(c), active(d))
		n.give(b, active(a), active(b), active(c))
		if !b.admits(c) || !b.admits(d) {
			t.Error("refused with a lease")
		}
		time.Sleep(membership.Lease + time.Second)
		n.refuses(b, c, d)
		n.prove(c, b, nil)
		if !b.admits(c) || !b.m.AllowsAddress(c.address) {
			t.Error("refused after the proof")
		}
		n.refuses(b, d)
	})
}

func TestWithoutAKeyTheLeaseDecides(t *testing.T) {
	for name, change := range map[string]func(*mesh, *device){
		"pinned again": func(n *mesh, b *device) { n.repin(b, n.devices["c"]); n.restart(b) },
		"the device of the key no longer manages": func(n *mesh, b *device) {
			for _, managers := range [][]string{{"a", "c"}, {"c"}} {
				n.must(b, "authority-set", membership.AuthoritySetParams{TailnetID: org, DeviceIDs: managers})
			}
		},
	} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, _, b, c := pair(t)
				n.meet(b, c)
				time.Sleep(membership.Lease + time.Second)
				if !b.admits(c) {
					t.Fatal("control: admitted by the list")
				}
				change(n, b)
				n.refuses(b, c)
			})
		})
	}
}

func TestRefusalByTheManagingDeviceOutlastsARestart(t *testing.T) {
	for name, also := range map[string]func(*mesh, *device, *device){
		"listed and proved": func(*mesh, *device, *device) {},
		"no signing key": func(n *mesh, b, _ *device) {
			b.stop()
			data, err := os.ReadFile(b.lists()[1])
			if err != nil {
				n.t.Fatal(err)
			}
			key := `"` + owner.public() + `"`
			for old, now := range map[string]string{`"signer":` + key: `"signer":null`, `"source":"a",`: "", `"older":[]`: `"older":[` + key + `]`} {
				data = []byte(strings.Replace(string(data), old, now, 1))
			}
			b.write(n.t, string(data))
			n.open(b)
		},
		"several managing devices": func(n *mesh, b, _ *device) {
			n.must(b, "authority-set", membership.AuthoritySetParams{TailnetID: org, DeviceIDs: []string{"a", "c"}})
		},
		"not in the list": func(n *mesh, b, _ *device) {
			n.replace(b, active(n.devices["a"]), active(b))
		},
	} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, a, b, c := pair(t)
				n.meet(b, c)
				also(n, b, c)
				n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
				if !b.m.AllowsAddress(c.address) {
					t.Fatal("control: the lease admits c")
				}
				n.must(a, "member-revoke", membership.RevokeParams{OperationID: "x", TailnetID: org, DeviceIDs: []string{"b"}, ExpectedRevision: 1, Confirmed: true, Reason: "test"})
				if _, err := n.call(b, "roster-fetch", membership.FetchParams{TailnetID: org}); err == nil {
					t.Fatal("control: the managing device refuses b")
				}
				n.refuses(b, c)
				n.away()
				_, _ = n.call(b, "roster-fetch", membership.FetchParams{TailnetID: org})
				n.refuses(b, c)
				n.restart(b)
				n.refuses(b, c)
				if refused := string(n.saved(b)["refused"]); refused != "true" {
					t.Errorf("the refusal is not stored: %q", refused)
				}
			})
		})
	}
}

func (n *mesh) proveSecondKey(b, c *device) string {
	n.t.Helper()
	other := newDevice("spare").keyTo(b.serverPublic())
	talk := n.talk(b, other)
	talk.send("roster-exchange", hello("c", nil))
	talk.send("roster-proof", map[string]any{"answer": answerNaming(n.t, c, b, nonceOf(n.t, talk.read()), other)})
	if line, _ := talk.line(); !strings.Contains(line, "roster-digest") {
		n.t.Fatalf("control: the exchange with the second key: %s", line)
	}
	return other
}

func (n *mesh) record(b, c *device) {
	n.t.Helper()
	n.set(func() { n.reports = true })
	n.must(c, "member-announce", membership.AnnounceParams{OperationID: "c", TailnetID: org, Address: c.address, ClientPublicByServer: map[string]string{}})
	n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
}

func TestOnlyOneKeyOfADevice(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, _, b, c := pair(t)
		other := n.proveSecondKey(b, c)
		time.Sleep(membership.Lease + time.Second)
		if !b.m.Admits(other) || b.admits(c) {
			t.Error("without a recorded key only the proved one counts")
		}
		n.record(b, c)
		if b.m.Admits(other) || !b.admits(c) {
			t.Error("with a recorded key only that one counts")
		}
	})
}

func TestProofOfOneKeyDoesNotAdmitAnother(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, _, b, c := pair(t)
		other := n.proveSecondKey(b, c)
		n.record(b, c)
		check := func(step string, admitted, listed bool) {
			t.Helper()
			if b.m.Admits(other) {
				t.Errorf("%s: the key that is not recorded was admitted", step)
			}
			if b.admits(c) != admitted || b.m.AllowsAddress(c.address) != admitted {
				t.Errorf("%s: in %v, out %v, want %v", step, b.admits(c), b.m.AllowsAddress(c.address), admitted)
			}
			if got := slices.Contains(n.status(b).Listed, "c"); got != listed {
				t.Errorf("%s: listed %v, want %v", step, got, listed)
			}
		}
		check("with a lease", true, false)
		n.away()
		time.Sleep(membership.Lease + time.Second)
		check("without a lease", false, false)
		n.meet(b, c)
		check("after the latest proof, which replaces the earlier one", true, true)
	})
}

func TestPeerThatWentBackUsesTheLease(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, _, b, c := pair(t)
		n.run(b)
		n.reaches("the proof", 10*time.Second, func() bool { return len(n.seen("b", "c", "roster-exchange")) > 0 })
		n.prove(c, b, nil)
		n.set(func() { n.old["c"] = true })
		time.Sleep(2 * time.Minute)
		if b.admits(c) {
			t.Error("the proof of the newer version still counts")
		}
		if !b.m.AllowsAddress(c.address) {
			t.Error("the lease no longer admits it")
		}
		n.away()
		time.Sleep(membership.Lease + time.Minute)
		n.refuses(b, c)
		n.set(func() { n.old["c"] = false })
		n.restart(c)
		n.run(c)
		n.reaches("c is back", 2*time.Minute, func() bool { return b.admits(c) && c.admits(b) })
		n.connected(b, c)
	})
}

func TestProofOfAPeerThatWentBackIsClearedAfterAFailedWrite(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, _, b, c := pair(t)
		n.prove(c, b, nil)
		if !b.admits(c) {
			t.Fatal("control: the proof counts")
		}
		n.set(func() { n.old["c"] = true })
		n.away()
		dir := filepath.Dir(b.path)
		t.Cleanup(func() { _ = os.Chmod(dir, 0700) })
		if err := os.Chmod(dir, 0500); err != nil {
			t.Fatal(err)
		}
		n.run(b)
		n.reaches("c answers", 5*time.Second, func() bool { return len(n.seen("b", "c", "roster-exchange")) > 0 })
		time.Sleep(time.Second)
		if !b.admits(c) {
			t.Fatal("control: the proof could not be cleared")
		}
		if err := os.Chmod(dir, 0700); err != nil {
			t.Fatal(err)
		}
		n.reaches("the proof is cleared", 10*time.Second, func() bool { return !b.admits(c) })
		if len(b.proofs()) != 0 {
			t.Error("the proof is still in the file")
		}
	})
}

func TestRemovedWhileOnTheOldVersionStaysRefused(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, _, b, c := pair(t)
		n.meet(b, c)
		c.stop()
		n.give(b, removal(c))
		n.away()
		n.open(c)
		n.run(b)
		n.run(c)
		time.Sleep(3 * time.Minute)
		n.refuses(b, c)
		n.refuses(c, b)
		if !n.has(c, removal(c)) {
			t.Error("c did not learn that it was removed")
		}
	})
}

func TestLaterJoinStartsAgain(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, _, b, c := pair(t)
		n.meet(b, c)
		again := owner.sign(c, "active", 2, 3)
		n.give(b, removal(c))
		n.refuses(b, c)
		n.give(b, again)
		if !b.m.AllowsAddress(c.address) || b.admits(c) {
			t.Error("a new join is judged by the lease, and its earlier proof is gone")
		}
		time.Sleep(membership.Lease + time.Second)
		n.refuses(b, c)
		n.prove(c, b, &again)
		if !b.admits(c) || !b.m.AllowsAddress(c.address) {
			t.Error("refused after the proof of the new join")
		}
	})
}

func TestListChangeEndsConnections(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := reported(t)
		a, b, c, d := all[0], all[1], all[2], all[3]
		n.put(a, active(a), active(b), active(c), active(d))
		n.give(b, active(a), active(b), active(c), active(d))
		judged := make(chan bool, 9)
		b.m.SetHooks(func(string, uint64, string) { judged <- b.admits(c) }, func() bool { return true })
		n.give(b, removal(c))
		select {
		case admitted := <-judged:
			if admitted {
				t.Error("the open connection would stay")
			}
		default:
			t.Error("nobody was told to judge the open connections again")
		}
	})
}

func TestListThatCannotBeReadForAMoment(t *testing.T) {
	for name, who := range map[string]int{"a member": 1, "the managing device": 0} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, all := reported(t)
				n.put(all[0], active(all[0]), active(all[1]), active(all[2]), active(all[3]))
				n.give(all[1], active(all[0]), active(all[1]), active(all[2]), active(all[3]))
				d, peer := all[who], all[2]
				d.stop()
				content, _ := os.ReadFile(d.lists()[1])
				mode := func(mode os.FileMode) {
					for _, path := range d.lists() {
						if err := os.Chmod(path, mode); err != nil {
							t.Fatal(err)
						}
					}
				}
				mode(0400)
				n.open(d)
				n.must(d, "roster-fetch", membership.FetchParams{TailnetID: org})
				if d.admits(peer) != (who == 0) || !d.m.SignedRosterDamaged() {
					t.Errorf("admits %v, damaged %v", d.admits(peer), d.m.SignedRosterDamaged())
				}
				if data, _ := os.ReadFile(d.lists()[1]); string(data) != string(content) {
					t.Error("the file changed")
				}
				n.run(d)
				time.Sleep(10 * time.Minute)
				mode(0600)
				n.reaches("the list", 31*time.Second, func() bool { return !d.m.SignedRosterDamaged() })
				if !d.admits(peer) || !n.believes(d, owner) {
					t.Error("not as before")
				}
			})
		})
	}
}

func TestTheSwitchOffLeavesOnlyTheLease(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := pair(t)
		n.meet(b, c)
		n.connected(b, c)
		files := map[string]string{}
		for _, path := range append(b.lists(), c.lists()...) {
			data, _ := os.ReadFile(path)
			files[path] = string(data)
		}
		n.off = true
		for _, d := range []*device{a, b, c} {
			n.restart(d)
		}
		n.refuses(b, c)
		talk := n.talk(b, c.keyTo(b.serverPublic()))
		talk.send("roster-exchange", hello("c", nil))
		if line, _ := talk.line(); strings.Contains(line, "roster-challenge") || strings.Contains(line, "ROSTER_REFUSED") {
			t.Errorf("the exchange answered: %s", line)
		}
		if _, err := n.call(b, "signed-roster-get", rosterexchange.GetParams{TailnetID: org}); membership.Code(err) != "MEMBERSHIP_NOT_INITIALIZED" {
			t.Errorf("reading the list: %v", err)
		}
		before := len(n.seen("b", "c", "roster-exchange"))
		n.run(b)
		n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
		time.Sleep(2 * time.Minute)
		if s := n.status(b); !s.MemberReady || s.Listed != nil || s.Removed != nil || len(n.seen("b", "c", "roster-exchange")) != before {
			t.Errorf("status %+v, or an exchange was begun", s)
		}
		for path, data := range files {
			if now, _ := os.ReadFile(path); string(now) != data {
				t.Error("a file of the list changed")
			}
		}
		n.off = false
		for _, d := range []*device{b, c} {
			n.restart(d)
		}
		n.connected(b, c)
	})
}

func TestTheSwitchOffIgnoresADamagedList(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, _, b, c := pair(t)
		b.stop()
		b.write(t, "{")
		n.off = true
		n.open(b)
		n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
		if s := n.status(b); b.m.SignedRosterDamaged() || !s.MemberReady || !b.m.AllowsAddress(c.address) {
			t.Errorf("a file that is not used decides: %+v", s)
		}
		if data, _ := os.ReadFile(b.lists()[1]); string(data) != "{" {
			t.Error("the file changed")
		}
	})
}

func TestOneSidedProofIsRepaired(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, _, b, c := pair(t)
		n.prove(c, b, nil)
		n.away()
		time.Sleep(membership.Lease + time.Second)
		if s := n.status(b); s.MemberReady || !slices.Equal(s.Listed, []string{"c"}) {
			t.Fatalf("control: b has the proof of c and no lease: %+v", s)
		}
		if s := n.status(c); s.MemberReady || len(s.Listed) != 0 {
			t.Fatalf("control: c has neither a proof of b nor a lease: %+v", s)
		}
		if !b.admits(c) || !b.m.AllowsAddress(c.address) {
			t.Error("b refuses c although it has the proof")
		}
		n.refuses(c, b)
		n.run(b)
		n.run(c)
		n.reaches("the other proof", 10*time.Second, func() bool { return c.admits(b) })
		n.connected(b, c)
		for _, d := range []*device{b, c} {
			if n.status(d).MemberReady {
				t.Errorf("control: %s reached the managing device", d.id)
			}
		}
	})
}

func TestFileFromTheEarlierBuild(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := learned(t)
		b, c, d := all[1], all[2], all[3]
		n.prove(d, b, nil)
		b.stop()
		data, err := os.ReadFile(b.lists()[1])
		if err != nil {
			t.Fatal(err)
		}
		earlier := unnumbered(data)
		if earlier == string(data) || !strings.Contains(earlier, `"proven":[{`) {
			t.Fatalf("control: the file has a number and a proof: %s", data)
		}
		if os.Remove(b.lists()[0]) != nil || os.WriteFile(b.lists()[1], []byte(earlier), 0600) != nil {
			t.Fatal("no file of the earlier build")
		}
		n.open(b)
		if b.m.SignedRosterDamaged() || !n.believes(b, owner) || !n.has(b, removal(c)) {
			t.Error("the key or the removal is gone")
		}
		if n.status(b).MemberReady || !b.admits(d) || !b.m.AllowsAddress(d.address) {
			t.Error("the proof is gone, or a lease hides that")
		}
		n.refuses(b, c)
		first, _ := os.ReadFile(b.lists()[0])
		second, _ := os.ReadFile(b.lists()[1])
		if string(first) != string(second) || unnumbered(second) != earlier || string(second) == earlier {
			t.Errorf("not two equal files with a number: %s and %s", first, second)
		}
		n.must(b, "roster-fetch", membership.FetchParams{TailnetID: org})
		n.refuses(b, c)
	})
}
