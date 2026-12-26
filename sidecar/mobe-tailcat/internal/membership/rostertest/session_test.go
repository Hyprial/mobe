// What ends a control connection or a data connection, and what a failed write or a
// forgotten organization leaves behind.
//
// pull asks for the first page and returns the event of the answer, or an empty string
// when the connection is closed. A tap that needs the test to change something while an
// exchange is running does it between two frames, so no timing is involved.
// recordAll reports the keys of all members, so that every member list has them.
package rostertest

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/controllog"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/rosterexchange"
)

func (c *talk) pull() string {
	request := map[string]any{"v": 3, "op": "roster-pull", "requestId": "q", "params": map[string]any{"after": ""}}
	if json.NewEncoder(c.conn).Encode(request) != nil {
		return ""
	}
	line, err := c.line()
	var f frame
	if err != nil || json.Unmarshal([]byte(line), &f) != nil {
		return ""
	}
	return f.Event
}

func (c *talk) challenge() (frame, bool) {
	var asked frame
	line, err := c.line()
	if err != nil || json.Unmarshal([]byte(line), &asked) != nil || asked.Op != "roster-exchange" ||
		c.reply(asked, "roster-challenge", nonce()) != nil {
		return asked, false
	}
	_, err = c.line()
	return asked, err == nil
}

func nonce() map[string]any { return map[string]any{"nonce": bytes.Repeat([]byte{1}, 32)} }

func noDigest() map[string]any {
	return map[string]any{"digest": strings.Repeat("0", 64), "signer": nil, "changes": []row{}}
}

func TestSameKeyInALaterJoinEndsTheConnection(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, _ := trio(t)
		n.put(a, active(a), active(b))
		first, _ := n.prove(b, a, nil)
		again := owner.sign(b, "active", 2, 2)
		second, line := n.prove(b, a, &again)
		if !strings.Contains(line, "roster-digest") {
			t.Fatalf("control: the second proof: %s", line)
		}
		if got := n.closed(a); !slices.Equal(got, []string{b.keyTo(a.serverPublic())}) || !a.admits(b) {
			t.Errorf("%d data connections of the earlier join closed, want 1", len(got))
		}
		if got := first.pull(); got != "" {
			t.Errorf("the control connection of the earlier join got %s", got)
		}
		if got := second.pull(); got != "roster-page" {
			t.Errorf("control: the new control connection got %q", got)
		}
	})
}

func TestConnectionFromBeforeARemovalStaysDead(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, _ := trio(t)
		n.put(a, active(a), active(b))
		before, _ := n.prove(b, a, nil)
		n.put(a, owner.sign(b, "device-removed", 1, 2))
		n.put(a, owner.sign(b, "active", 2, 3))
		if _, line := n.prove(b, a, nil); !strings.Contains(line, "roster-digest") {
			t.Fatalf("control: joined again: %s", line)
		}
		if got := before.pull(); got != "" {
			t.Errorf("a connection from before the removal got %s", got)
		}
	})
}

func TestRemovedPeerGetsNoFurtherRows(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		spaces := []string{}
		for i := range 60 {
			spaces = append(spaces, fmt.Sprintf("%03d", i)+strings.Repeat("s", 900))
		}
		rows := []row{active(a), active(b), active(c)}
		for i := range 20 {
			rows = append(rows, owner.sign(newDevice(fmt.Sprintf("m%02d", i)), "active", 1, 1, func(f map[string]any) { f["spaces"] = spaces }))
		}
		for part := range slices.Chunk(rows, 8) {
			n.put(a, part...)
		}
		var pushed, more atomic.Int64
		n.set(func() {
			n.taps["c"] = func(conn net.Conn, _ *device) {
				defer conn.Close()
				tap := newTalk(t, conn)
				asked, ok := tap.challenge()
				if !ok || tap.reply(asked, "roster-digest", noDigest()) != nil {
					return
				}
				if _, err := tap.line(); err != nil || tap.reply(asked, "roster-page", map[string]any{"rows": []row{}, "addresses": map[string]string{}, "next": ""}) != nil {
					return
				}
				line, err := tap.line()
				if err != nil || !strings.Contains(line, `"next":"m`) {
					return
				}
				pushed.Add(1)
				_, _ = n.call(a, "signed-roster-put", rosterexchange.PutParams{TailnetID: org, Signer: owner.public(), Rows: []row{owner.sign(c, "device-removed", 1, 2)}})
				_ = tap.reply(asked, "roster-accepted", map[string]any{})
				if _, err := tap.line(); err == nil {
					more.Add(1)
				}
			}
		})
		n.run(a)
		time.Sleep(time.Minute)
		if pushed.Load() != 1 || more.Load() != 0 {
			t.Errorf("%d first pages, want 1; %d pages after the removal", pushed.Load(), more.Load())
		}
	})
}

func TestForgottenDuringAnExchangeStaysForgotten(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.give(b, active(a), active(b), active(c))
		var pages atomic.Int64
		n.set(func() {
			n.taps["c"] = func(conn net.Conn, _ *device) {
				defer conn.Close()
				tap := newTalk(t, conn)
				asked, ok := tap.challenge()
				if !ok || tap.reply(asked, "roster-digest", noDigest()) != nil {
					return
				}
				if _, err := tap.line(); err != nil {
					return
				}
				_, _ = n.call(b, "tailnet-forget", membership.ForgetParams{OperationID: "f", TailnetID: org, Left: true})
				pages.Add(1)
				_ = tap.reply(asked, "roster-page", map[string]any{"rows": []row{active(newDevice("late"))}, "addresses": map[string]string{}, "next": ""})
			}
		})
		n.run(b)
		time.Sleep(time.Minute)
		if pages.Load() != 1 {
			t.Fatalf("control: forgotten during %d exchanges, want 1", pages.Load())
		}
		if data, err := os.ReadFile(b.path + ".signed-roster"); err != nil || unnumbered(data) != `{"schemaVersion":1,"tailnets":{}}` {
			t.Errorf("a late page came back: %s %v", data, err)
		}
		n.restart(b)
		if b.m.SignedRosterDamaged() {
			t.Error("the file cannot be read after a restart")
		}
	})
}

func TestForgettingFailsWhenTheListCannotBeDeleted(t *testing.T) {
	n := newMesh(t)
	a, b := newDevice("a"), newDevice("b")
	n.network(a, b)
	n.give(b, active(a), active(b))
	n.prove(a, b, nil)
	path := b.path + ".signed-roster"
	if os.Remove(path) != nil || os.Mkdir(path, 0700) != nil || os.WriteFile(filepath.Join(path, "x"), nil, 0600) != nil {
		t.Fatal("no obstacle")
	}
	forget := func(operation string) error {
		_, err := n.call(b, "tailnet-forget", membership.ForgetParams{OperationID: operation, TailnetID: org, Left: true})
		return err
	}
	if err := forget("f"); membership.Code(err) != "MEMBERSHIP_STORE_INVALID" {
		t.Errorf("the list stayed and forgetting reported %v", err)
	}
	if _, err := n.call(b, "membership-status", map[string]any{"tailnetId": org}); err != nil {
		t.Errorf("the organization went although its list stayed: %v", err)
	}
	if b.admits(a) {
		t.Error("a proof from a file that cannot be read is still used")
	}
	if err := forget("g"); err != nil {
		t.Errorf("a damaged list keeps the organization: %v", err)
	}
	for _, each := range b.lists() {
		if data, err := os.ReadFile(each); err != nil || unnumbered(data) != `{"schemaVersion":1,"tailnets":{}}` {
			t.Errorf("left behind: %s %v", data, err)
		}
	}
}

func TestFailedForgettingIsReportedToTheEngine(t *testing.T) {
	for name, suffix := range map[string]string{"the member list": "", "the signed list": ".signed-roster"} {
		t.Run(name, func(t *testing.T) {
			n := newMesh(t)
			a, b := newDevice("a"), newDevice("b")
			n.network(a, b)
			n.give(b, active(a), active(b))
			n.prove(a, b, nil)
			if !b.admits(a) {
				t.Fatal("control: a is recognized")
			}
			path := b.path + suffix
			if os.Remove(path) != nil || os.Mkdir(path, 0700) != nil || os.WriteFile(filepath.Join(path, "x"), nil, 0600) != nil {
				t.Fatal("no obstacle")
			}
			told := func() int {
				b.mu.Lock()
				defer b.mu.Unlock()
				return len(b.told)
			}
			before := told()
			_, err := n.call(b, "tailnet-forget", membership.ForgetParams{OperationID: "f", TailnetID: org, Left: true})
			if membership.Code(err) != "MEMBERSHIP_STORE_INVALID" || told() != before+1 || b.admits(a) {
				t.Errorf("%v, told %d times, still recognized %v", err, told()-before, b.admits(a))
			}
		})
	}
}

func TestNoOrganizationComesBackBesideAListThatCannotBeRead(t *testing.T) {
	for _, join := range []bool{false, true} {
		t.Run(map[bool]string{false: "created", true: "joined"}[join], func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n := newMesh(t)
				a, c, x := newDevice("a"), newDevice("c"), newDevice("x")
				n.network(a)
				n.put(a, active(a))
				var created struct{ Invite membership.InviteV3 }
				if err := json.Unmarshal(n.must(a, "invite-create", membership.CreateParams{OperationID: "i", TailnetID: org, SpaceID: org,
					ExpiresAtMs: time.Now().Add(10 * time.Minute).UnixMilli()}), &created); err != nil {
					t.Fatal(err)
				}
				enter := func() error {
					if join {
						_, err := n.call(c, "invite-redeem", membership.RedeemParams{OperationID: "r", Invite: created.Invite})
						return err
					}
					pin := membership.Authority{Owner: "owner-c", DeviceID: "c", MasterPublic: c.masterPublic(), ServerPublic: c.serverPublic(), Address: c.address, ControlPort: 7448}
					_, err := n.call(c, "membership-init", membership.InitParams{OperationID: "init", TailnetID: org, Authority: pin,
						Migration: membership.Migration{Source: "new", Completed: true}, Members: []membership.Member{c.member()}})
					return err
				}
				c.path = filepath.Join(t.TempDir(), "private", "membership.json")
				path := c.path + ".signed-roster"
				proof := map[string]any{"deviceId": "x", "join": 1, "masterPublic": x.masterPublic(), "serverPublic": x.serverPublic(), "connectionPublic": x.keyTo(c.serverPublic())}
				old, _ := json.Marshal(map[string]any{"schemaVersion": 1, "tailnets": map[string]any{org: map[string]any{
					"signer": owner.public(), "older": []string{}, "changes": []row{}, "offered": nil, "rows": []row{active(x)}, "proven": []any{proof}}}})
				if os.Mkdir(filepath.Dir(path), 0700) != nil || os.WriteFile(path, old, 0400) != nil {
					t.Fatal("no obstacle")
				}
				n.open(c)
				if !c.m.SignedRosterDamaged() {
					t.Fatal("control: the file cannot be read")
				}
				if err := enter(); membership.Code(err) != "MEMBERSHIP_STORE_INVALID" {
					t.Errorf("entered beside a list that cannot be read: %v", err)
				}
				if _, err := os.Stat(c.path); !os.IsNotExist(err) {
					t.Errorf("the member list was written: %v", err)
				}
				if err := os.Chmod(path, 0600); err != nil {
					t.Fatal(err)
				}
				n.run(c)
				time.Sleep(70 * time.Second)
				if c.m.SignedRosterDamaged() {
					t.Fatal("the file is whole and still counts as damaged")
				}
				if err := enter(); err != nil {
					t.Fatalf("entering after the file is whole: %v", err)
				}
				n.put(c)
				if data, _ := os.ReadFile(path); n.has(c, active(x)) || strings.Contains(string(data), x.keyTo(c.serverPublic())) {
					t.Error("rows or proofs of the old list are back")
				}
			})
		})
	}
}

func TestListThatStaysUnreadableIsNamedAfterTwoMinutes(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, all := reported(t)
		b, c := all[1], all[2]
		n.give(b, active(all[0]), active(b), active(c), active(all[3]))
		b.stop()
		mode := func(mode os.FileMode) {
			for _, path := range b.lists() {
				if err := os.Chmod(path, mode); err != nil {
					t.Fatal(err)
				}
			}
		}
		code := func() string {
			if s := n.status(b); s.Code != nil {
				return *s.Code
			}
			return ""
		}
		mode(0400)
		n.open(b)
		n.run(b)
		for range 11 {
			if got := code(); got == "ROSTER_DAMAGED" || got == "ROSTER_UNREADABLE" || b.admits(c) {
				t.Fatalf("too early: code %s, admits %v", got, b.admits(c))
			}
			time.Sleep(10 * time.Second)
		}
		time.Sleep(15 * time.Second)
		if got := code(); got != "ROSTER_UNREADABLE" || b.admits(c) {
			t.Errorf("after two minutes: code %s, admits %v", got, b.admits(c))
		}
		mode(0600)
		n.reaches("the list", 31*time.Second, func() bool { return b.admits(c) })
		if got := code(); got != "" {
			t.Errorf("readable again: code %s", got)
		}
	})
}

func TestStartDeletesListsOfUnknownOrganizations(t *testing.T) {
	n := newMesh(t)
	a, b := newDevice("a"), newDevice("b")
	n.network(a, b)
	n.put(a, active(a), active(b))
	a.stop()
	path := a.path + ".signed-roster"
	good, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	empty := `"tailnets":{"left":{"signer":null,"older":[],"changes":[],"offered":null,"rows":[],"proven":[]},`
	a.write(t, strings.Replace(string(good), `"tailnets":{`, empty, 1))
	n.open(a)
	if after, _ := os.ReadFile(path); unnumbered(after) != unnumbered(good) || a.m.SignedRosterDamaged() || !n.has(a, active(b)) {
		t.Errorf("after a start: %s", after)
	}
}

func TestFailedWriteUsesWhatIsOnDisk(t *testing.T) {
	for name, junk := range map[string]bool{"the new content arrived": false, "nothing can be read": true} {
		t.Run(name, func(t *testing.T) {
			n := newMesh(t)
			a, b := newDevice("a"), newDevice("b")
			n.network(a, b)
			n.put(a, active(a), active(b))
			n.prove(b, a, nil)
			path := a.path + ".signed-roster"
			before, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			removal := owner.sign(b, "device-removed", 1, 2)
			n.put(a, removal)
			after, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			if junk {
				after = []byte("{")
			}
			a.stop()
			a.dropped = nil
			a.write(t, string(before))
			n.open(a)
			if !a.admits(b) {
				t.Fatal("control: b is recognized before the write")
			}
			a.write(t, string(after))
			if os.Chmod(filepath.Dir(path), 0500) != nil {
				t.Fatal("no obstacle")
			}
			t.Cleanup(func() { _ = os.Chmod(filepath.Dir(path), 0700) })
			if err := n.submit(a, owner, nil, removal); membership.Code(err) != "MEMBERSHIP_STORE_INVALID" {
				t.Fatalf("control: the write fails: %v", err)
			}
			if a.admits(b) || !slices.Equal(n.closed(a), []string{b.keyTo(a.serverPublic())}) || a.m.SignedRosterDamaged() != junk {
				t.Errorf("recognized %v, %d connections closed, damaged %v", a.admits(b), len(n.closed(a)), a.m.SignedRosterDamaged())
			}
			if err := os.Chmod(filepath.Dir(path), 0700); err != nil {
				t.Fatal(err)
			}
			if err := n.submit(a, owner, nil, active(a)); (err != nil) != junk || !junk && !n.has(a, removal) {
				t.Errorf("the next update: %v", err)
			}
		})
	}
}

func TestRemovalRowIsCheckedAgainAfterTheAnswer(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.set(func() { n.reports = true })
		n.put(a, active(a), active(b), owner.sign(c, "device-removed", 1, 2))
		ask := func(connection string, between func()) string {
			talk := n.talk(a, connection)
			talk.send("roster-exchange", hello("c", nil))
			nonce := nonceOf(t, talk.read())
			between()
			talk.send("roster-proof", map[string]any{"answer": answerNaming(t, c, a, nonce, connection)})
			line, _ := talk.line()
			return line
		}
		own := c.keyTo(a.serverPublic())
		if line := ask(own, func() {}); !strings.Contains(line, "roster-removed") {
			t.Fatalf("control: %s", line)
		}
		if line := ask(own, func() { n.put(a, owner.sign(c, "member-removed", 1, 3)) }); line != refusal {
			t.Errorf("the row changed before the answer: %s", line)
		}
		n.must(b, "member-announce", membership.AnnounceParams{OperationID: "b", TailnetID: org, Address: b.address, ClientPublicByServer: map[string]string{}})
		if line := ask(b.keyTo(a.serverPublic()), func() {}); line != refusal {
			t.Errorf("over a connection that belongs to another device: %s", line)
		}
	})
}

func TestOnlyAValidRemovalOfThisDeviceCounts(t *testing.T) {
	stranger := newDevice("x")
	for name, test := range map[string]struct {
		row   func(b *device) row
		valid bool
	}{
		"its removal":          {func(b *device) row { return owner.sign(b, "device-removed", 2, 3) }, true},
		"of another device":    {func(*device) row { return owner.sign(stranger, "device-removed", 1, 2) }, false},
		"an active row":        {func(b *device) row { return owner.sign(b, "active", 2, 3) }, false},
		"a foreign signature":  {func(b *device) row { return newSigner("x").sign(b, "device-removed", 2, 3) }, false},
		"of an earlier join":   {func(b *device) row { return owner.sign(b, "device-removed", 1, 9) }, false},
		"something else there": {func(*device) row { return row{Raw: []byte("{}"), Signature: []byte{}} }, false},
	} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, a, b, c := trio(t)
				n.give(b, active(a), owner.sign(b, "active", 2, 2), active(c))
				var asked atomic.Int64
				n.set(func() {
					n.taps["c"] = func(conn net.Conn, _ *device) {
						defer conn.Close()
						tap := newTalk(t, conn)
						if request, ok := tap.challenge(); ok {
							asked.Add(1)
							_ = tap.reply(request, "roster-removed", map[string]any{"row": test.row(b)})
						}
					}
				})
				n.run(b)
				time.Sleep(32 * time.Second)
				if got := asked.Load(); test.valid && got > 2 || !test.valid && got < 7 {
					t.Errorf("asked %d times in 32 seconds", got)
				}
				if n.has(b, test.row(b)) != test.valid {
					t.Error("the list took a row that does not count, or missed one that does")
				}
			})
		})
	}
}

func TestAnActiveRowIsNoRemoval(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.give(b, active(a), owner.sign(b, "device-removed", 1, 2), active(c))
		var asked atomic.Int64
		n.set(func() {
			n.taps["c"] = func(conn net.Conn, _ *device) {
				defer conn.Close()
				tap := newTalk(t, conn)
				if request, ok := tap.challenge(); ok {
					asked.Add(1)
					_ = tap.reply(request, "roster-removed", map[string]any{"row": active(b)})
				}
			}
		})
		n.run(b)
		time.Sleep(32 * time.Second)
		if got := asked.Load(); got < 7 {
			t.Errorf("asked %d times in 32 seconds, as if the answer counted", got)
		}
	})
}

func TestOneConnectionHasALimit(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, _ := trio(t)
		n.put(a, active(a), active(b))
		talk, _ := n.prove(b, a, nil)
		served := 0
		for served < 600 && talk.pull() == "roster-page" {
			served++
		}
		if served < 206 || served > 256 {
			t.Errorf("%d pages over one connection", served)
		}
	})
}

func TestLateFirstFrameDoesNotExtendTheConnection(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, _ := trio(t)
		n.put(a, active(a), active(b))
		start := time.Now()
		talk := n.talk(a, b.keyTo(a.serverPublic()))
		time.Sleep(membership.Timeout - 5*time.Second)
		talk.send("roster-exchange", hello("b", nil))
		nonceOf(t, talk.read())
		_, _ = talk.line()
		if got := time.Since(start); got > membership.Timeout+time.Second {
			t.Errorf("the connection lasted %v", got)
		}
	})
}

func TestListChangeReachesAPeerAtOnce(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, _ := trio(t)
		n.set(func() { n.down[[2]string{"a", "c"}], n.down[[2]string{"b", "c"}] = true, true })
		n.put(a, active(a), active(b))
		n.put(b)
		n.run(a)
		n.run(b)
		n.reaches("the first list", 10*time.Second, func() bool { return n.has(b, active(a)) && a.admits(b) && b.admits(a) })
		time.Sleep(20 * time.Second)
		news := owner.sign(b, "active", 1, 2)
		n.put(a, news)
		n.reaches("a changed row", 3*time.Second, func() bool { return n.has(b, news) })
	})
}

func TestAnExchangeWritesNoControlLogLine(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, _ := trio(t)
		n.put(a, active(a), active(b))
		var mu sync.Mutex
		var lines []string
		written := func() []string {
			synctest.Wait()
			mu.Lock()
			defer mu.Unlock()
			return slices.Clone(lines)
		}
		a.m.SetControlLog(controllog.New(func(format string, args ...any) {
			mu.Lock()
			defer mu.Unlock()
			lines = append(lines, fmt.Sprintf(format, args...))
		}))
		exchange, _ := n.prove(b, a, nil)
		if got := exchange.pull(); got != "roster-page" {
			t.Fatalf("control: the exchange got %q", got)
		}
		exchange.conn.Close()
		if got := written(); len(got) != 0 {
			t.Errorf("an exchange wrote %q", got)
		}
		plain := n.talk(a, b.keyTo(a.serverPublic()))
		if err := json.NewEncoder(plain.conn).Encode(map[string]any{"v": membership.PeerVersion, "op": "roster-fetch", "requestId": "q", "params": map[string]any{}}); err != nil {
			t.Fatal(err)
		}
		plain.conn.Close()
		if got := written(); len(got) != 1 || !strings.HasPrefix(got[0], "control-log served ") {
			t.Errorf("control: another request wrote %q, want one line", got)
		}
	})
}

func TestTheConnectingDeviceWaitsForTheChallenge(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, c := trio(t)
		n.give(b, active(a), active(b), active(c))
		early := make(chan string, 16)
		n.set(func() {
			n.taps["c"] = func(conn net.Conn, _ *device) {
				defer conn.Close()
				tap := newTalk(t, conn)
				if line, err := tap.line(); err != nil || !strings.Contains(line, "roster-exchange") {
					return
				}
				_ = conn.SetReadDeadline(time.Now().Add(time.Second))
				more, err := tap.line()
				if !errors.Is(err, os.ErrDeadlineExceeded) {
					more += " " + fmt.Sprint(err)
				}
				select {
				case early <- more:
				default:
				}
			}
		})
		n.run(b)
		select {
		case got := <-early:
			if got != "" {
				t.Errorf("before the challenge the connecting device sent %q", got)
			}
		case <-time.After(time.Minute):
			t.Fatal("control: no exchange was started")
		}
	})
}

func TestDataRightAfterTheFirstFrameIsNotTakenAsAnAnswer(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		n, a, b, _ := trio(t)
		n.put(a, active(a), active(b))
		c := n.talk(a, b.keyTo(a.serverPublic()))
		first, err := json.Marshal(map[string]any{"v": 3, "op": "roster-exchange", "requestId": "q", "params": hello(b.id, nil)})
		if err != nil {
			t.Fatal(err)
		}
		early := `{"v":3,"op":"roster-proof","requestId":"q","params":{"answer":""}}`
		if _, err := c.conn.Write([]byte(string(first) + "\n" + early + "\n")); err != nil {
			t.Fatal(err)
		}
		c.send("roster-proof", map[string]any{"answer": answer(t, b, a, nonceOf(t, c.read()))})
		if got := c.read(); got.Event != "roster-digest" {
			t.Errorf("the right answer after early data got %+v", got)
		}
	})
}

func recordedKey(members []membership.Member, of, at *device) string {
	for _, m := range members {
		if m.DeviceID == of.id {
			return m.ClientPublicByServer[at.serverPublic()]
		}
	}
	return ""
}

func stateOf(members []membership.Member, of *device) string {
	for _, m := range members {
		if m.DeviceID == of.id {
			return m.State
		}
	}
	return ""
}

func (n *mesh) recordAll() {
	n.t.Helper()
	n.set(func() { n.reports = true })
	for _, id := range n.order[1:] {
		d := n.devices[id]
		n.must(d, "member-announce", membership.AnnounceParams{OperationID: id, TailnetID: org, Address: d.address, ClientPublicByServer: map[string]string{}})
	}
	for _, id := range n.order {
		n.must(n.devices[id], "roster-fetch", membership.FetchParams{TailnetID: org})
	}
}

func TestRemovedMemberIsDisconnectedAndRefused(t *testing.T) {
	for name, recorded := range map[string]bool{"recorded key, no proof": true, "proof, no recorded key": false} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, a, b, _ := trio(t)
				n.put(a, active(a), active(b))
				n.put(b)
				key := b.keyTo(a.serverPublic())
				want, proved := "", []string{key}
				if recorded {
					n.recordAll()
					want, proved = key, nil
				} else {
					n.prove(b, a, nil)
				}
				if got := recordedKey(n.status(a).Members, b, a); got != want || !slices.Equal(a.proofs(), proved) || !a.admits(b) {
					t.Fatalf("control: recorded %q, proved %v, admitted %v", got, a.proofs(), a.admits(b))
				}
				judged := make(chan bool, 9)
				a.m.SetHooks(func(string, uint64, string) { judged <- a.admits(b) || a.m.AllowsAddress(b.address) }, func() bool { return true })
				n.must(a, "member-revoke", membership.RevokeParams{OperationID: "x", TailnetID: org, DeviceIDs: []string{"b"},
					ExpectedRevision: n.status(a).Revision, Confirmed: true, Reason: "test"})
				if len(judged) == 0 || <-judged {
					t.Error("the open connections would stay")
				}
				a.m.SetHooks(func(string, uint64, string) {}, func() bool { return true })
				n.run(a)
				n.run(b)
				time.Sleep(20 * time.Second)
				if a.admits(b) || a.m.AllowsAddress(b.address) {
					t.Errorf("admitted afterwards: in %v, out %v", a.admits(b), a.m.AllowsAddress(b.address))
				}
			})
		})
	}
}

func TestRemovalInTheListEndsConnectionsWhateverRecognizedThem(t *testing.T) {
	for name, recorded := range map[string]bool{"recorded key, no proof": true, "proof, no recorded key": false} {
		for at, holder := range map[string]int{"the managing device": 0, "a member": 1} {
			t.Run(name+" at "+at, func(t *testing.T) {
				synctest.Test(t, func(t *testing.T) {
					n, a, b, c := trio(t)
					if recorded {
						n.recordAll()
					}
					n.put(a, active(a), active(b), active(c))
					n.give(b, active(a), active(b), active(c))
					d := []*device{a, b}[holder]
					key := c.keyTo(d.serverPublic())
					want, proved, closed := "", []string{"c"}, []string{key}
					if recorded {
						want, proved, closed = key, nil, nil
					} else {
						n.prove(c, d, nil)
					}
					before := n.status(d)
					if got := recordedKey(before.Members, c, d); got != want || !slices.Equal(before.Listed, proved) || !d.admits(c) || !d.m.AllowsAddress(c.address) {
						t.Fatalf("control: recorded %q, proved %v, in %v, out %v", got, before.Listed, d.admits(c), d.m.AllowsAddress(c.address))
					}
					judged := make(chan bool, 9)
					d.m.SetHooks(func(string, uint64, string) { judged <- d.admits(c) || d.m.AllowsAddress(c.address) }, func() bool { return true })
					n.give(d, removal(c))
					admitted := true
					for len(judged) > 0 {
						admitted = <-judged
					}
					if admitted {
						t.Error("the open connections would stay")
					}
					if got := n.closed(d); !slices.Equal(got, closed) {
						t.Errorf("closed %v, want %v", got, closed)
					}
					after := n.status(d)
					if !after.MemberReady || stateOf(after.Members, c) != "active" {
						t.Fatalf("control: the lease lasts and c is active in the member list: %+v", after)
					}
					n.refuses(d, c)
					n.prove(c, d, nil)
					n.refuses(d, c)
					n.restart(d)
					n.must(d, "roster-fetch", membership.FetchParams{TailnetID: org})
					n.refuses(d, c)
				})
			})
		}
	}
}

func TestFirstListOfTheManagingDeviceIsJudgedAtOnce(t *testing.T) {
	for name, stays := range map[string]bool{"b is removed in it": false, "nobody is removed in it": true} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, a, b, _ := trio(t)
				n.recordAll()
				if len(n.list(a).Rows) != 0 || recordedKey(n.status(a).Members, b, a) == "" || !a.admits(b) || !a.m.AllowsAddress(b.address) {
					t.Fatal("control: without a list b is admitted by its recorded key")
				}
				judged := make(chan bool, 9)
				a.m.SetHooks(func(string, uint64, string) { judged <- a.admits(b) && a.m.AllowsAddress(b.address) }, func() bool { return true })
				own := removal(b)
				if stays {
					own = active(b)
				}
				n.put(a, active(a), own)
				if len(judged) == 0 {
					t.Error("nobody was told to judge the open connections")
				}
				for len(judged) > 0 {
					if admitted := <-judged; admitted != stays {
						t.Errorf("judged as admitted: %v, want %v", admitted, stays)
					}
				}
				if stateOf(n.status(a).Members, b) != "active" || len(n.closed(a)) != 0 {
					t.Errorf("control: b is active in the member list and proved no key: %v", n.closed(a))
				}
				if a.admits(b) != stays || a.m.AllowsAddress(b.address) != stays {
					t.Errorf("in %v, out %v, want %v", a.admits(b), a.m.AllowsAddress(b.address), stays)
				}
			})
		})
	}
}

func TestFirstListFromTheManagingDeviceIsJudgedAtOnce(t *testing.T) {
	for name, stays := range map[string]bool{"c is removed in it": false, "nobody is removed in it": true} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n, a, b, c := trio(t)
				n.recordAll()
				own := removal(c)
				if stays {
					own = active(c)
				}
				n.put(a, active(a), active(b), own)
				if len(n.list(b).Rows) != 0 || !b.admits(c) || !b.m.AllowsAddress(c.address) {
					t.Fatal("control: without a list c is admitted by its recorded key")
				}
				judged := make(chan bool, 9)
				b.m.SetHooks(func(string, uint64, string) { judged <- b.admits(c) && b.m.AllowsAddress(c.address) }, func() bool { return true })
				n.put(b)
				ctx, cancel := context.WithCancel(context.Background())
				done := make(chan struct{})
				go func() { defer close(done); b.m.Roster().Run(ctx) }()
				time.Sleep(5 * time.Second)
				cancel()
				<-done
				if !n.has(b, own) || stateOf(n.status(b).Members, c) != "active" {
					t.Fatal("control: b has the list and c is active in its member list")
				}
				admitted, always := !stays, true
				for len(judged) > 0 {
					admitted = <-judged
					always = always && admitted
				}
				if admitted != stays || stays && !always {
					t.Errorf("last judged as admitted: %v, always %v, want %v", admitted, always, stays)
				}
			})
		})
	}
}
