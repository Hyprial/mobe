// Who gets what on the accepting side, and which proofs count.
package rostertest

import (
	"encoding/json"
	"maps"
	"net"
	"slices"
	"strings"
	"testing"
	"testing/synctest"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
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
		if b.admits(c) {
			t.Error("admitted without a current lease")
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
