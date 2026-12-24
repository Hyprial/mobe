// What a device that knows the keys of the notice, or not, can make a member believe.
// Every refused notice leaves the file as it is, byte for byte, and the old address in use.
package addresstest

import (
	"bufio"
	"encoding/json"
	"net"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/connproof"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"tailscale.com/types/key"
)

type claim struct {
	device, address string
	number          int64
	as              *device
	keys            *device
	answer          func(nonce []byte, right []byte) []byte
	during          func()
}

type reply struct {
	V         int    `json:"v"`
	Event     string `json:"event"`
	RequestID string `json:"requestId"`
	Data      struct {
		Nonce []byte `json:"nonce"`
	} `json:"data"`
	Code string `json:"code"`
}

func (n *mesh) tell(to *device, c claim) (string, []byte) {
	n.t.Helper()
	near, far := net.Pipe()
	defer near.Close()
	_ = near.SetDeadline(time.Now().Add(20 * time.Second))
	go to.m.ServeControl(far, c.as.keyTo(to))
	reader := bufio.NewReader(near)
	send := func(op string, params any) {
		if err := json.NewEncoder(near).Encode(map[string]any{"v": 3, "op": op, "requestId": "one", "params": params}); err != nil {
			n.t.Fatal(err)
		}
	}
	read := func() (out reply) {
		line, err := reader.ReadBytes('\n')
		if err != nil || json.Unmarshal(line, &out) != nil {
			n.t.Fatalf("no reply: %v", err)
		}
		return out
	}
	send("address-notice", map[string]any{"tailnetId": org, "deviceId": c.device, "address": c.address, "number": c.number})
	asked := read()
	if asked.Event != "address-challenge" || len(asked.Data.Nonce) != 32 {
		n.t.Fatalf("no challenge: %+v", asked)
	}
	k, t := c.keys.sender(), to.sender()
	right, err := connproof.Prove(c.as.master, connproof.Exchange{
		Nonce: [32]byte(asked.Data.Nonce), Org: org,
		ConnectingDevice: c.device, ConnectingMaster: k.MasterPublic, ConnectingServer: k.ServerPublic,
		AcceptingDevice: to.id, AcceptingMaster: t.MasterPublic, AcceptingServer: t.ServerPublic,
		ConnectionPublic: c.as.keyTo(to),
	})
	answer := right[:]
	if err != nil {
		answer = make([]byte, 32)
	}
	if c.answer != nil {
		answer = c.answer(asked.Data.Nonce, answer)
	}
	if c.during != nil {
		c.during()
	}
	send("address-proof", map[string]any{"answer": answer})
	return read().Event, answer
}

func quiet(t *testing.T) (*mesh, *device, *device, *device) {
	t.Helper()
	n, d := network(t, "a", "b", "c")
	n.eventually("b is settled", n.settled(d[1]))
	return n, d[0], d[1], d[2]
}

func (n *mesh) unchanged(what string, d, manager *device, before string) {
	n.t.Helper()
	if n.bytes(d, ".addresses") != before {
		n.t.Fatalf("%s: the file changed", what)
	}
	since := n.mark()
	if err := n.fetch(d); err != nil {
		n.t.Fatalf("%s: %v", what, err)
	}
	tried := n.toward(d, manager, since)
	if len(tried) == 0 {
		n.t.Fatalf("%s: nothing was tried", what)
	}
	for _, a := range tried {
		if a.address != manager.address || !a.reached {
			n.t.Fatalf("%s: another address was tried", what)
		}
	}
}

func TestARefusedNoticeChangesNothing(t *testing.T) {
	t.Parallel()
	n, a, b, c := quiet(t)
	stranger := &device{id: "x", master: key.NewNode(), server: key.NewNode()}
	now := time.Now().UnixMilli()
	elsewhere := a.at(9)
	everywhere := func(from *device, pin membership.Authority) *device {
		if from == b && pin.Address == elsewhere {
			return a
		}
		return nil
	}
	flip := func(_, right []byte) []byte { right[0] ^= 1; return right }
	cases := []struct {
		name  string
		route bool
		claim claim
	}{
		{"wrong proof", true, claim{device: "a", address: elsewhere, number: now, as: a, keys: a, answer: flip}},
		{"empty proof", true, claim{device: "a", address: elsewhere, number: now, as: a, keys: a, answer: func(_, _ []byte) []byte { return []byte{} }}},
		{"right device number, keys of a stranger", true, claim{device: "a", address: elsewhere, number: now, as: stranger, keys: stranger}},
		{"right device number, own keys named as the pinned ones", true, claim{device: "a", address: elsewhere, number: now, as: stranger, keys: a}},
		{"another member for the managing device", true, claim{device: "a", address: elsewhere, number: now, as: c, keys: c}},
		{"another member with the address of the managing device", true, claim{device: "c", address: elsewhere, number: now, as: c, keys: c}},
		{"a device that is not a member", true, claim{device: "x", address: stranger.at(9), number: now, as: stranger, keys: stranger}},
		{"nobody answers at the address", false, claim{device: "a", address: elsewhere, number: now, as: a, keys: a}},
		{"no address", true, claim{device: "a", address: "", number: now, as: a, keys: a}},
		{"no number", true, claim{device: "a", address: elsewhere, number: 0, as: a, keys: a}},
	}
	before := n.bytes(b, ".addresses")
	for _, x := range cases {
		n.set(func() {
			n.route = nil
			if x.route {
				n.route = everywhere
			}
		})
		if event, _ := n.tell(b, x.claim); event != "error" {
			t.Fatalf("%s: %s", x.name, event)
		}
		n.unchanged(x.name, b, a, before)
	}
	n.set(func() { n.route = everywhere })
	if event, _ := n.tell(b, claim{device: "a", address: elsewhere, number: now, as: a, keys: a}); event != "address-saved" {
		t.Fatalf("the control was refused: %s", event)
	}
	if n.learned(b, a).Address != elsewhere {
		t.Fatal("the control was not stored")
	}
}

func TestAnOldNoticeCannotComeBack(t *testing.T) {
	t.Parallel()
	n, a, b, _ := quiet(t)
	n.set(func() {
		n.route = func(from *device, pin membership.Authority) *device {
			if from == b && (pin.Address == a.at(2) || pin.Address == a.at(3)) {
				return a
			}
			return nil
		}
	})
	number := time.Now().UnixMilli()
	first := claim{device: "a", address: a.at(2), number: number, as: a, keys: a}
	event, recorded := n.tell(b, first)
	if event != "address-saved" {
		t.Fatal(event)
	}
	if event, _ := n.tell(b, claim{device: "a", address: a.at(3), number: number + 1, as: a, keys: a}); event != "address-saved" {
		t.Fatal(event)
	}
	before := n.bytes(b, ".addresses")
	refused := func(what string, c claim) {
		t.Helper()
		if event, _ := n.tell(b, c); event != "error" {
			t.Fatalf("%s: %s", what, event)
		}
		if n.bytes(b, ".addresses") != before {
			t.Fatalf("%s: the file changed", what)
		}
	}
	copied := first
	copied.answer = func(_, _ []byte) []byte { return recorded }
	refused("recorded answer", copied)
	refused("older number", first)
	same := first
	same.number = number + 1
	refused("the same number for another address", same)
	copied.number = number + 2
	refused("recorded answer with a higher number", copied)
	refused("nobody answers at the next address", claim{device: "a", address: a.at(9), number: number + 3, as: a, keys: a})
	n.set(func() { n.route = nil })
	if event, _ := n.tell(b, claim{device: "a", address: a.at(3), number: number + 1, as: a, keys: a}); event != "address-saved" || n.bytes(b, ".addresses") != before {
		t.Fatal("a repeated notice is not confirmed as it is")
	}
	if err := n.fetch(b); err != nil {
		t.Fatal(err)
	}
}

func TestADeviceRemovedDuringTheNoticeIsRefused(t *testing.T) {
	t.Parallel()
	for _, moment := range []string{"before the proof", "during the call back"} {
		t.Run(moment, func(t *testing.T) { t.Parallel(); removedDuringTheNotice(t, moment == "before the proof") })
	}
}

func removedDuringTheNotice(t *testing.T, early bool) {
	n, a, b, c := quiet(t)
	n.set(func() {
		n.route = func(from *device, pin membership.Authority) *device {
			if from == b && pin.Address == c.at(9) {
				return c
			}
			return nil
		}
	})
	before := n.bytes(b, ".addresses")
	remove := func() {
		n.eventually("c is removed", func() bool {
			_, err := n.call(a, "member-revoke", membership.RevokeParams{OperationID: "remove", TailnetID: org, DeviceIDs: []string{"c"},
				ExpectedRevision: n.status(a).Revision, Confirmed: true, Reason: "test"})
			return err == nil
		})
		if err := n.fetch(b); err != nil {
			t.Error(err)
		}
	}
	said, called := claim{device: "c", address: c.at(9), number: time.Now().UnixMilli(), as: c, keys: c}, false
	if early {
		said.during = remove
	} else {
		n.set(func() {
			n.reached = func(from *device, address string) {
				if from == b && address == c.at(9) {
					called = true
					remove()
				}
			}
		})
	}
	if event, _ := n.tell(b, said); event != "error" || called == early {
		t.Fatal(event, called)
	}
	n.unchanged("removed device", b, a, before)
}
