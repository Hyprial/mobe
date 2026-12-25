package connproof

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/redeemproof"
	"go4.org/mem"
	"tailscale.com/types/key"
)

const seedPrefix = "mobe-connection-proof-test/"

func private(label string) key.NodePrivate {
	sum := sha256.Sum256([]byte(seedPrefix + label))
	sum[0] &= 248
	sum[31] &= 127
	sum[31] |= 64
	return key.NodePrivateFromRaw32(mem.B(sum[:]))
}

func public(label string) string { return private(label).Public().String() }

func connection(t *testing.T, master, server string) string {
	t.Helper()
	derived, err := keys.DeriveClientPrivate(private(master), private(server).Public())
	if err != nil {
		t.Fatal(err)
	}
	return derived.Public().String()
}

func between(t *testing.T, from, to string) Exchange {
	t.Helper()
	return Exchange{
		Nonce: sha256.Sum256([]byte(from + to)), Org: "group-1",
		ConnectingDevice: from, ConnectingMaster: public(from + "/master"), ConnectingServer: public(from + "/server"),
		AcceptingDevice: to, AcceptingMaster: public(to + "/master"), AcceptingServer: public(to + "/server"),
		ConnectionPublic: connection(t, from+"/master", to+"/server"),
	}
}

func proof(t *testing.T) (Exchange, [32]byte) {
	t.Helper()
	e := between(t, "a", "b")
	answer, err := Prove(private("a/master"), e)
	if err != nil || !Verify(private("b/server"), e, answer) {
		t.Fatalf("valid proof refused: %v", err)
	}
	return e, answer
}

func TestSharedExamples(t *testing.T) {
	data, err := os.ReadFile("../../../../contract/fixtures/connection-proof/examples.json")
	if err != nil {
		t.Fatal(err)
	}
	var file struct {
		Purpose, SeedPrefix string
		Examples            []struct {
			Name, ConnectingMasterLabel, AcceptingServerLabel, Message, Answer string
			Exchange                                                           struct {
				Nonce, Org, ConnectingDevice, ConnectingMaster, ConnectingServer string
				AcceptingDevice, AcceptingMaster, AcceptingServer                string
				ConnectionPublic                                                 string
			}
		}
	}
	if err := json.Unmarshal(data, &file); err != nil {
		t.Fatal(err)
	}
	if file.Purpose != Purpose || file.SeedPrefix != seedPrefix || len(file.Examples) != 2 {
		t.Fatal("shared constants differ")
	}
	for _, item := range file.Examples {
		x := item.Exchange
		e := Exchange{
			Org:              x.Org,
			ConnectingDevice: x.ConnectingDevice, ConnectingMaster: x.ConnectingMaster, ConnectingServer: x.ConnectingServer,
			AcceptingDevice: x.AcceptingDevice, AcceptingMaster: x.AcceptingMaster, AcceptingServer: x.AcceptingServer,
			ConnectionPublic: x.ConnectionPublic,
		}
		if n, err := hex.Decode(e.Nonce[:], []byte(x.Nonce)); err != nil || n != 32 {
			t.Fatalf("%s: nonce", item.Name)
		}
		if got := hex.EncodeToString(e.message()); got != item.Message {
			t.Errorf("%s: message %s", item.Name, got)
		}
		answer, err := Prove(private(item.ConnectingMasterLabel), e)
		if err != nil || hex.EncodeToString(answer[:]) != item.Answer {
			t.Errorf("%s: answer %x, %v", item.Name, answer, err)
		}
		if !Verify(private(item.AcceptingServerLabel), e, answer) {
			t.Errorf("%s: refused", item.Name)
		}
	}
}

func TestAnswerHoldsForOneExchangeOnly(t *testing.T) {
	e, answer := proof(t)
	cases := map[string]func(*Exchange){
		"another nonce":             func(e *Exchange) { e.Nonce[31] ^= 1 },
		"another connection key":    func(e *Exchange) { e.ConnectionPublic = public("c/connection") },
		"third device's connection": func(e *Exchange) { e.ConnectionPublic = connection(t, "c/master", "b/server") },
		"org":                       func(e *Exchange) { e.Org = "group-2" },
		"connecting device":         func(e *Exchange) { e.ConnectingDevice = "c" },
		"connecting master":         func(e *Exchange) { e.ConnectingMaster = public("c/master") },
		"connecting server":         func(e *Exchange) { e.ConnectingServer = public("c/server") },
		"accepting device":          func(e *Exchange) { e.AcceptingDevice = "c" },
		"accepting master":          func(e *Exchange) { e.AcceptingMaster = public("c/master") },
	}
	for name, change := range cases {
		other := e
		change(&other)
		if Verify(private("b/server"), other, answer) {
			t.Errorf("%s: accepted", name)
		}
	}
	for name, changed := range map[string][32]byte{"zero": {}, "one bit": flip(answer)} {
		if Verify(private("b/server"), e, changed) {
			t.Errorf("%s answer: accepted", name)
		}
	}
}

func flip(answer [32]byte) [32]byte {
	answer[31] ^= 1
	return answer
}

func TestDirectionsAndRelay(t *testing.T) {
	forward, answer := proof(t)
	back := between(t, "b", "a")
	backAnswer, err := Prove(private("b/master"), back)
	if err != nil || !Verify(private("a/server"), back, backAnswer) {
		t.Fatalf("reverse proof refused: %v", err)
	}
	if Verify(private("a/server"), back, answer) || Verify(private("b/server"), forward, backAnswer) {
		t.Error("an answer of one direction was accepted in the other")
	}
	back.Nonce = forward.Nonce
	if Verify(private("a/server"), back, answer) {
		t.Error("the same nonce made the directions alike")
	}

	elsewhere := forward
	elsewhere.AcceptingServer = public("c/server")
	if Verify(private("c/server"), elsewhere, answer) {
		t.Error("the answer was accepted under another accepting server key")
	}

	toThird := between(t, "a", "c")
	toThird.Nonce = forward.Nonce
	relayed, err := Prove(private("a/master"), toThird)
	if err != nil {
		t.Fatal(err)
	}
	seen := forward
	seen.ConnectionPublic = connection(t, "c/master", "b/server")
	if Verify(private("b/server"), forward, relayed) || Verify(private("b/server"), seen, relayed) || Verify(private("b/server"), seen, answer) {
		t.Error("a relayed answer was accepted")
	}
}

func TestProveAnswersOnlyForItself(t *testing.T) {
	e, _ := proof(t)
	for name, claimed := range map[string]string{
		"a key of nobody":          public("c/connection"),
		"another device's key":     connection(t, "c/master", "b/server"),
		"own key for another peer": connection(t, "a/master", "c/server"),
	} {
		other := e
		other.ConnectionPublic = claimed
		if _, err := Prove(private("a/master"), other); err != ErrInvalidInput {
			t.Errorf("%s: %v", name, err)
		}
	}
	for name, master := range map[string]key.NodePrivate{
		"zero": {}, "another device": private("c/master"), "own server key": private("a/server"),
	} {
		if _, err := Prove(master, e); err != ErrInvalidInput {
			t.Errorf("%s private key: %v", name, err)
		}
	}
}

func TestPrivateKeyMustMatch(t *testing.T) {
	e, answer := proof(t)
	for name, server := range map[string]key.NodePrivate{
		"zero": {}, "another device": private("c/server"), "own master key": private("b/master"),
	} {
		if Verify(server, e, answer) {
			t.Errorf("%s private key: accepted", name)
		}
	}
	toThird, err := redeemproof.MAC(private("a/master"), public("c/server"), e.Nonce, Purpose, e.message())
	if err != nil || Verify(private("c/server"), e, toThird) {
		t.Errorf("a server key other than acceptingServer was used: %v", err)
	}
	foreign := e
	foreign.ConnectionPublic = connection(t, "c/master", "b/server")
	if _, err := Prove(private("c/master"), foreign); err != ErrInvalidInput {
		t.Errorf("a master key other than connectingMaster was used: %v", err)
	}
	forged, err := redeemproof.MAC(private("c/master"), e.AcceptingServer, e.Nonce, Purpose, e.message())
	if err != nil || Verify(private("b/server"), e, forged) {
		t.Errorf("answer of another device's private key accepted: %v", err)
	}
}

func TestMalformedExchangeIsRefusedWithACorrectMAC(t *testing.T) {
	good, _ := proof(t)
	signed := func(e Exchange) [32]byte {
		mac, err := redeemproof.MAC(private("a/master"), good.AcceptingServer, e.Nonce, Purpose, e.message())
		if err != nil {
			t.Fatal(err)
		}
		return mac
	}
	for field := range 3 {
		longest := good
		*[]*string{&longest.Org, &longest.ConnectingDevice, &longest.AcceptingDevice}[field] = strings.Repeat("o", 1024)
		if !Verify(private("b/server"), longest, signed(longest)) {
			t.Fatalf("control: the helper's answer was refused for text field %d", field)
		}
	}
	refused := func(name string, e Exchange) {
		t.Helper()
		if _, err := Prove(private("a/master"), e); err != ErrInvalidInput {
			t.Errorf("%s: Prove %v", name, err)
		}
		if Verify(private("b/server"), e, signed(e)) {
			t.Errorf("%s: Verify accepted", name)
		}
	}

	texts := []string{"", strings.Repeat("o", 1025), "x\xff", "x\ufffd"}
	for i, value := range texts {
		for field := range 3 {
			e := good
			*[]*string{&e.Org, &e.ConnectingDevice, &e.AcceptingDevice}[field] = value
			refused(fmt.Sprintf("text field %d value %d", field, i), e)
		}
	}

	nodes := func(e *Exchange) []*string {
		return []*string{&e.ConnectingMaster, &e.ConnectingServer, &e.AcceptingMaster, &e.AcceptingServer, &e.ConnectionPublic}
	}
	zeros := strings.Repeat("0", 64)
	bad := map[string]string{
		"empty": "", "all zero": "nodekey:" + zeros, "low order": "nodekey:01" + zeros[2:],
		"not canonical": "nodekey:" + strings.Repeat("f", 64), "short": "nodekey:01",
		"no prefix": strings.TrimPrefix(good.ConnectingServer, "nodekey:"),
		"uppercase": "nodekey:" + strings.ToUpper(strings.TrimPrefix(good.ConnectingServer, "nodekey:")),
	}
	for field := range 5 {
		for name, value := range bad {
			e := good
			*nodes(&e)[field] = value
			refused(fmt.Sprintf("%s key %d", name, field), e)
		}
		for second := field + 1; second < 5; second++ {
			e := good
			*nodes(&e)[second] = *nodes(&e)[field]
			refused(fmt.Sprintf("one key as %d and %d", field, second), e)
		}
	}

	e := good
	e.Nonce = [32]byte{}
	refused("zero nonce", e)
	e = good
	e.AcceptingDevice = e.ConnectingDevice
	refused("one device on both sides", e)
}

func TestInvitationProofsAndConnectionProofAreSeparate(t *testing.T) {
	e, answer := proof(t)
	master, server := private("a/master"), private("b/server")

	bearer := redeemproof.Context{
		Peer: e.ConnectionPublic, AuthorityID: e.AcceptingDevice, AuthorityServer: e.AcceptingServer,
		TailnetID: e.Org, SpaceID: "space-1", InviteID: "invite-1", Generation: "1",
		MasterPublic: e.ConnectingMaster, OperationID: "operation-1", Challenge: e.Nonce,
	}
	bearerAnswer, err := redeemproof.Prove(master, bearer)
	if err != nil || !redeemproof.Verify(server, bearer, bearerAnswer) {
		t.Fatalf("control: bearer proof: %v", err)
	}
	check := redeemproof.Check{
		Peer: e.ConnectionPublic, AuthorityID: e.AcceptingDevice, AuthorityServer: e.AcceptingServer,
		TailnetID: e.Org, InviteID: "invite-1", Digest: "digest", RequestID: "request-1", Owner: "owner",
		DeviceID: e.ConnectingDevice, MasterPublic: e.ConnectingMaster, ServerPublic: e.ConnectingServer,
		Challenge: e.Nonce,
	}
	checkAnswer, err := check.Prove(master)
	if err != nil || !check.Verify(server, checkAnswer) {
		t.Fatalf("control: invitation check: %v", err)
	}
	otherPurpose, err := redeemproof.MAC(master, e.AcceptingServer, e.Nonce, redeemproof.Purpose, e.message())
	if err != nil {
		t.Fatal(err)
	}
	for name, other := range map[string][32]byte{"bearer": bearerAnswer, "check": checkAnswer, "purpose": otherPurpose} {
		if Verify(server, e, other) {
			t.Errorf("%s proof accepted as a connection proof", name)
		}
	}
	if redeemproof.Verify(server, bearer, answer) || check.Verify(server, answer) {
		t.Error("connection proof accepted as an invitation proof")
	}
}
