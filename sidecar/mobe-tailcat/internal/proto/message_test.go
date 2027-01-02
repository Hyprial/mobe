package proto

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/exposuregate"
)

func vFrame(fields string) string {
	if fields == "" {
		return `{"v":` + strconv.Itoa(Version) + `}`
	}
	return `{"v":` + strconv.Itoa(Version) + `,` + fields + `}`
}

func upFixture() map[string]any {
	return map[string]any{"v": Version, "op": "up", "requestId": "up", "keyFile": "/a/dev.key", "addressFile": "/a/dev.addr", "membershipStore": "/a/membership.json", "owner": "alice", "deviceId": "laptop", "inboundTarget": "unix:/a/zenoh.sock"}
}

func TestUpAcceptsRelayWithRosterAndSlots(t *testing.T) {
	for _, signed := range []bool{false, true} {
		p := upFixture()
		p["relay"] = map[string]any{"address": "relay.example.com:443", "stunPort": 3478}
		p["slots"] = []string{"tcp:127.0.0.1:0"}
		if signed {
			p["signedRoster"] = true
		}
		line, err := json.Marshal(p)
		if err != nil {
			t.Fatal(err)
		}
		cmd, err := ParseCommand(line)
		if err != nil {
			t.Fatalf("valid up.relay rejected: %v", err)
		}
		if cmd.RequestID != "up" || cmd.Up == nil || cmd.Up.SignedRoster != signed || len(cmd.Up.Slots) != 1 || cmd.Up.Slots[0] != "tcp:127.0.0.1:0" || cmd.Up.DERP != nil || cmd.Up.DERPMapURL != "" {
			t.Fatal("relay changed request correlation, roster, slots or legacy DERP settings")
		}
	}
}

func TestUpRejectsInvalidOrConflictingRelay(t *testing.T) {
	base, err := json.Marshal(upFixture())
	if err != nil {
		t.Fatal(err)
	}
	const valid = `{"address":"relay.example.com:443","stunPort":0}`
	for _, input := range []string{
		`null`, `{}`, `{"address":"relay.example.com:443"}`,
		`{"address":"relay.example.com:443","stunPort":null}`,
		`{"address":"relay.example.com:443","stunPort":1234}`,
		`{"address":"relay.example.com:443","stunPort":0,"insecureForTests":true}`,
		`{"address":"relay.example.com:443","stunPort":0,"certSHA256":"bad"}`,
		`{"address":"relay.example.com:443","stunPort":0,"stunPort":3478}`,
		valid + `,"relay":` + valid,
		valid + `,"derpMapURL":"https://map.example.com/"`,
		valid + `,"derpMapURL":""`, valid + `,"derpMapURL":null`,
		valid + `,"derp":null`,
		valid + `,"derp":{"host":"127.0.0.1","derpPort":443,"stunPort":3478}`,
	} {
		line := string(base[:len(base)-1]) + `,"relay":` + input + `}`
		if !json.Valid([]byte(line)) {
			t.Fatal("invalid fixture JSON")
		}
		if _, err := ParseCommand([]byte(line)); !IsProtocolError(err) {
			t.Errorf("expected protocol rejection for %s", input)
		}
	}
}

func TestParseUpV7(t *testing.T) {
	cases := []map[string]any{{}, {"inboundTarget": "tcp:127.0.0.1:7443"}, {"slots": []string{"/a/s0", "/a/s1"}, "slotHoldMs": 10000}, {"slots": []string{"tcp:127.0.0.1:0", "tcp:127.0.0.1:0"}}, {"derp": map[string]any{"host": "127.0.0.1", "derpPort": 3340, "stunPort": 3341, "insecureForTests": true}}, {"derpMapURL": "https://derpmap.hyprial.ai/map.json", "derpMapCacheDir": "/a/cache"}, {"signedRoster": true}, {"signedRoster": false}}
	for _, extra := range cases {
		p := upFixture()
		for k, v := range extra {
			p[k] = v
		}
		b, _ := json.Marshal(p)
		c, err := ParseCommand(b)
		if err != nil {
			t.Fatal(err)
		}
		if c.RequestID != "up" || c.Up.ControlPort != 7448 || c.Up.PeerPort != 7447 || c.Up.MembershipStore != "/a/membership.json" || c.Up.SignedRoster != (extra["signedRoster"] == true) {
			t.Fatal("lost up fields")
		}
	}
	invalid := []map[string]any{{"allow": []string{}}, {"allowAny": false}, {"keyFile": "relative"}, {"addressFile": "relative"}, {"membershipStore": "relative"}, {"owner": ""}, {"deviceId": ""}, {"requestId": ""}, {"requestId": strings.Repeat("r", 129)}, {"inboundTarget": "127.0.0.1:7443"}, {"inboundTarget": "tcp:0.0.0.0:7443"}, {"inboundTarget": "tcp:192.168.1.2:7443"}, {"inboundTarget": "tcp:127.0.0.2:7443"}, {"inboundTarget": "tcp:[::1]:7443"}, {"inboundTarget": "tcp:localhost:7443"}, {"inboundTarget": "tcp:127.0.0.1:0"}, {"inboundTarget": "tcp:127.0.0.1:70000"}, {"inboundTarget": "tcp/127.0.0.1:7443"}, {"inboundTarget": "unix:relative"}, {"peerPort": 70000}, {"controlPort": 7447}, {"controlPort": 70000}, {"derp": map[string]any{"host": "127.0.0.1"}}, {"derpMapURL": "http://bad"}, {"slots": []string{"relative"}}, {"slots": []string{"/a/s0", "/a/s0"}}, {"slots": []string{"tcp:127.0.0.1:51230", "tcp:127.0.0.1:51230"}}, {"slots": []string{"tcp:0.0.0.0:0"}}, {"slots": []string{"/a/s0"}, "slotHoldMs": -1}, {"slotHoldMs": 1000}, {"signedRoster": "yes"}}
	for _, extra := range invalid {
		p := upFixture()
		for k, v := range extra {
			p[k] = v
		}
		b, _ := json.Marshal(p)
		if _, err := ParseCommand(b); err == nil {
			t.Fatalf("accepted invalid up field %v", extra)
		}
	}
	for _, field := range []string{"keyFile", "addressFile", "membershipStore", "owner", "deviceId", "requestId", "inboundTarget"} {
		p := upFixture()
		delete(p, field)
		b, _ := json.Marshal(p)
		if _, err := ParseCommand(b); err == nil {
			t.Fatal("accepted missing", field)
		}
	}
}
func TestParseCommandPositive(t *testing.T) {
	dir := t.TempDir()
	if err := os.Chmod(dir, 0700); err != nil {
		t.Fatal(err)
	}
	target, err := json.Marshal("unix:" + filepath.Join(dir, "backend"))
	if err != nil {
		t.Fatal(err)
	}
	lines := []string{
		vFrame(`"op":"map-peer","peer":"a","address":"tcPlaceholder","slot":"/a/slot-00"`),
		vFrame(`"op":"map-peer","peer":"a","address":"tcPlaceholder","slot":"tcp:127.0.0.1:0","port":8447`),
		vFrame(`"op":"unmap-peer","peer":"a","requestId":"r"`),
		vFrame(`"op":"expose","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"allow"`),
		vFrame(`"op":"expose","port":8447,"target":` + string(target) + `,"proxyProtocol":"v2","admission":"allow"`),
		vFrame(`"op":"unexpose","port":8447`),
		vFrame(`"op":"peer-key","addr":"[fd7a::1]:8447"`),
		vFrame(`"op":"derive-client-key","requestId":"r","serverPublic":"nodekey:abc"`),
		vFrame(`"op":"status"`), vFrame(`"op":"down"`),
	}
	for _, line := range lines {
		c, err := ParseCommand([]byte(line))
		if err != nil {
			t.Fatal(err)
		}
		if c.Op == "map-peer" && (c.Peer != "a" || c.Slot == "" || c.Port == 0) {
			t.Fatal("lost map fields")
		}
		if c.Op == "expose" && c.Admission != AdmissionAllow {
			t.Fatal("open default")
		}
	}
}
func TestParseCommandNegative(t *testing.T) {
	lines := []string{
		`no json`,
		`{"op":"status"}`,
		`{"v":2,"op":"status"}`,
		`{"v":3,"op":"status"}`,
		`{"v":4,"op":"status"}`,
		`{"v":5,"op":"status"}`,
		`{"v":6,"op":"status"}`,
		`{"v":"7","op":"status"}`,
		vFrame(""),
		vFrame(`"op":"unknown"`),
		vFrame(`"op":"status","extra":1`),
		vFrame(`"op":"status","peer":"a"`),
		vFrame(`"op":"map-peer","peer":"a"`),
		vFrame(`"op":"map-peer","peer":"a","address":"tcPlaceholder"`),
		vFrame(`"op":"map-peer","peer":"a","address":"tcPlaceholder","slot":"relative"`),
		vFrame(`"op":"map-peer","peer":"a","address":"tcPlaceholder","slot":"tcp:10.0.0.9:443"`),
		vFrame(`"op":"map-peer","peer":"","address":"tcPlaceholder","slot":"/a/s0"`),
		vFrame(`"op":"map-peer","peer":"a","address":"http://bad","slot":"/a/s0"`),
		vFrame(`"op":"unmap-peer","peer":"a","port":1`),
		vFrame(`"op":"allow","keys":[],"allowAny":false`),
		vFrame(`"op":"expose","port":1,"target":"tcp:127.0.0.1:80","proxyProtocol":"v1"`),
		vFrame(`"op":"expose","port":1,"target":"tcp:127.0.0.1:80","proxyProtocol":"","admission":"any"`),
		vFrame(`"op":"expose","port":1,"target":"tcp:192.168.1.1:80","proxyProtocol":""`),
		vFrame(`"op":"expose","port":1,"target":"unix:relative","proxyProtocol":""`),
		vFrame(`"op":"expose","port":1,"proxyProtocol":""`),
		vFrame(`"op":"unexpose","port":0`),
		vFrame(`"op":"peer-key","addr":"bad"`),
		vFrame(`"op":"status"`) + " " + vFrame(""),
	}
	for _, line := range lines {
		if _, err := ParseCommand([]byte(line)); err == nil {
			t.Fatalf("accepted %s", line)
		}
	}
}
func TestParseExposeKeys(t *testing.T) {
	keyA := "nodekey:0000000000000000000000000000000000000000000000000000000000000001"
	keyB := "nodekey:0000000000000000000000000000000000000000000000000000000000000002"
	positive := map[string]struct {
		keys []string
		want int
	}{
		"one key":   {[]string{keyA}, 1},
		"two keys":  {[]string{keyA, keyB}, 2},
		"empty set": {[]string{}, 0},
	}
	for name, tc := range positive {
		body, err := json.Marshal(map[string]any{
			"v": Version, "op": "expose", "requestId": "r", "port": 8447,
			"target": "tcp:127.0.0.1:8080", "proxyProtocol": "",
			"admission": "keys", "keys": tc.keys,
		})
		if err != nil {
			t.Fatal(err)
		}
		command, err := ParseCommand(body)
		if err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if command.Admission != AdmissionKeys || len(command.Keys) != tc.want {
			t.Fatalf("%s: admission %q keys %v", name, command.Admission, command.Keys)
		}
		for i, want := range tc.keys {
			if command.Keys[i] != want {
				t.Fatalf("%s: key %d = %q, want %q", name, i, command.Keys[i], want)
			}
		}
	}
	negative := map[string]string{
		"absent admission":       vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":""`),
		"empty admission":        vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":""`),
		"keys mode without keys": vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys"`),
		"keys mode with null":    vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keys":null`),
		"keys on allow":          vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"allow","keys":[]`),
		"keys on any":            vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"any","keys":[]`),
		"keys without admission": vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","keys":[]`),
		"keys not an array":      vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keys":"nodekey:abcd"`),
		"key not a string":       vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keys":[1]`),
		"null key in array":      vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keys":[null]`),
		"key not a nodekey":      vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keys":["not-a-key"]`),
		"key too short":          vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keys":["nodekey:abcd"]`),
		"key not hex":            vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keys":["nodekey:zz0000000000000000000000000000000000000000000000000000000000000000"]`),
		"zero key":               vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keys":["nodekey:0000000000000000000000000000000000000000000000000000000000000000"]`),
		"one bad key":            vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keys":["` + keyA + `","nodekey:abcd"]`),
		"duplicate key":          vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keys":["` + keyA + `","` + keyA + `"]`),
		"upper hex":              vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keys":["nodekey:` + strings.Repeat("A", 64) + `"]`),
		"missing prefix":         vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keys":["` + strings.Repeat("a", 64) + `"]`),
		"upper prefix":           vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keys":["NODEKEY:` + strings.Repeat("0", 63) + `1"]`),
		"duplicate keys field":   vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keys":["` + keyA + `"],"keys":[]`),
		"capitalised Keys field": vFrame(`"op":"expose","requestId":"r","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","Keys":[]`),
	}
	for name, line := range negative {
		if _, err := ParseCommand([]byte(line)); err == nil {
			t.Fatalf("%s was accepted", name)
		}
	}

	atCap := make([]string, exposuregate.MaxKeys)
	for i := range atCap {
		atCap[i] = fmt.Sprintf("nodekey:%064x", i+1)
	}
	bodyAtCap, err := json.Marshal(map[string]any{
		"v": Version, "op": "expose", "requestId": "cap-ok", "port": 8447,
		"target": "tcp:127.0.0.1:8080", "proxyProtocol": "",
		"admission": "keys", "keys": atCap,
	})
	if err != nil {
		t.Fatal(err)
	}
	if cmd, err := ParseCommand(bodyAtCap); err != nil || len(cmd.Keys) != exposuregate.MaxKeys {
		t.Fatalf("at-cap keys failed: len=%d err=%v", len(cmd.Keys), err)
	}
	overCap := append(atCap, fmt.Sprintf("nodekey:%064x", exposuregate.MaxKeys+1))
	bodyOverCap, err := json.Marshal(map[string]any{
		"v": Version, "op": "expose", "requestId": "cap-over", "port": 8447,
		"target": "tcp:127.0.0.1:8080", "proxyProtocol": "",
		"admission": "keys", "keys": overCap,
	})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := ParseCommand(bodyOverCap); err == nil {
		t.Fatal("over-cap keys was accepted")
	}
}

func TestEventsRoundTrip(t *testing.T) {
	zero := 0
	one := 1
	events := []Event{Hello("0.1.0", "tailcat"), State("Starting"), RunningState("nodekey:a", "nodekey:b", nil, nil), RunningState("nodekey:a", "nodekey:b", []PeerMapping{{Peer: "p", Slot: "/a/s0"}}, []string{"/a/s0"}), SlotMapped("p", "/a/s0"), PeerUnmapped("p"), Exposed(8447, "unix:/a/backend", "v2", AdmissionAllow, nil), Exposed(8448, "tcp:127.0.0.1:8080", "", AdmissionKeys, &one), Exposed(8449, "tcp:127.0.0.1:8081", "", AdmissionKeys, &zero), Unexposed(8447), PeerKey("[fd7a::1]:8447", true, "nodekey:a"), PeerKey("[fd7a::1]:8447", false, ""), Error(CodeBadRequest, "nope"), Exited()}
	for _, event := range events {
		b, _ := json.Marshal(event)
		parsed, err := ParseEvent(b)
		if err != nil || parsed.Event != event.Event {
			t.Fatalf("%s: %v", b, err)
		}
		if event.Event == "state" && !strings.Contains(string(b), `"peers":`) {
			t.Fatal("missing peers")
		}
		if event.Event == "exposed" && event.Admission != nil {
			if *event.Admission == AdmissionKeys && (parsed.KeyCount == nil || *parsed.KeyCount != *event.KeyCount) {
				t.Fatalf("keys exposed lost keyCount: %s", b)
			}
			if *event.Admission == AdmissionAllow && strings.Contains(string(b), `"keyCount"`) {
				t.Fatalf("allow exposed serialized keyCount: %s", b)
			}
		}
	}
}
func TestParseStateConnectionTelemetry(t *testing.T) {
	line := []byte(vFrame(`"event":"state","state":"Running","peers":[],"connectionTelemetry":{"ringCapacity":16,"slots":[{"peer":"a","slot":"tcp:127.0.0.1:41001","mapPort":41001,"dialFailureCount":2,"lastDialError":"refused","closedCount":1,"errorCounts":{"eof":1},"recent":[{"peer":"a","slot":"tcp:127.0.0.1:41001","mapPort":41001,"bytesIn":17,"bytesOut":19,"durationMs":23,"closeSide":"peer","errors":{"in":"reset","out":"eof"}}]}]}`))
	event, err := ParseEvent(line)
	if err != nil {
		t.Fatal(err)
	}
	slot := event.ConnectionTelemetry.Slots[0]
	if slot.DialFailureCount != 2 || slot.LastDialError != "refused" || slot.Recent[0].BytesOut != 19 {
		t.Fatal("lost telemetry")
	}
}
func TestParseEventNegative(t *testing.T) {
	for _, line := range []string{
		`{"v":5,"event":"state","state":"Down","peers":[]}`,
		`{"v":6,"event":"state","state":"Down","peers":[]}`,
		vFrame(`"event":"unknown"`),
		vFrame(`"event":"exited","extra":1`),
		vFrame(`"event":"exposed","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keys":[]`),
		vFrame(`"event":"exposed","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys"`),
		vFrame(`"event":"exposed","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keyCount":null`),
		vFrame(`"event":"exposed","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keyCount":-1`),
		vFrame(`"event":"exposed","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"keys","keyCount":4097`),
		vFrame(`"event":"exposed","port":8447,"target":"tcp:127.0.0.1:8080","proxyProtocol":"","admission":"allow","keyCount":0`),
		vFrame(`"event":"client-key-derived","serverPublic":"nodekey:a","clientPublic":"nodekey:b"`),
	} {
		if _, err := ParseEvent([]byte(line)); err == nil {
			t.Fatalf("invalid event accepted: %s", line)
		}
	}
}

func TestMailboxUUIDBindingContract(t *testing.T) {
	const (
		orgUUID = "7b9f4e2a-6c1d-4a8e-9b3f-2d5e8c1a4f70"
		peer    = "nodekey:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
		authPub = "nodekey:fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"
		ct      = "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo0NTY3ODkwMTIzNDU2Nzg5MA"
	)

	sealLine := vFrame(`"op":"mailbox-seal","requestId":"ms-uuid-1","binding":{"requestId":"req-uuid-1","mailboxId":"mb-uuid-1","org":"` + orgUUID + `","uid":"sub-oidc-uuid-9876","owner":"bob","devicePublicKey":"` + peer + `","expiresAtMs":1793076000000},"payload":"placeholder-uuid-payload"`)
	sealCmd, err := ParseCommand([]byte(sealLine))
	if err != nil {
		t.Fatalf("mailbox-seal with UUID binding.org rejected: %v", err)
	}
	if sealCmd.Op != "mailbox-seal" || sealCmd.MailboxSeal == nil || sealCmd.MailboxSeal.Binding.Org != orgUUID {
		t.Fatalf("mailbox-seal lost UUID binding.org: %+v", sealCmd)
	}

	openLine := vFrame(`"op":"mailbox-open","requestId":"mo-uuid-1","authorityServerPublic":"` + authPub + `","binding":{"requestId":"req-uuid-1","mailboxId":"mb-uuid-1","org":"` + orgUUID + `","uid":"sub-oidc-uuid-9876"},"ciphertext":"` + ct + `"`)
	openCmd, err := ParseCommand([]byte(openLine))
	if err != nil {
		t.Fatalf("mailbox-open with UUID binding.org rejected: %v", err)
	}
	if openCmd.Op != "mailbox-open" || openCmd.MailboxOpen == nil || openCmd.MailboxOpen.Binding.Org != orgUUID || openCmd.MailboxOpen.AuthorityServerPublic != authPub {
		t.Fatalf("mailbox-open lost UUID binding.org or authority pin: %+v", openCmd)
	}

	invalid := []string{
		vFrame(`"op":"mailbox-seal","requestId":"ms-empty-org","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"","uid":"sub-1","owner":"bob","devicePublicKey":"` + peer + `","expiresAtMs":1793076000000},"payload":"p"`),
		vFrame(`"op":"mailbox-seal","requestId":"ms-extra-orgid","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"` + orgUUID + `","orgId":"` + orgUUID + `","uid":"sub-1","owner":"bob","devicePublicKey":"` + peer + `","expiresAtMs":1793076000000},"payload":"p"`),
		vFrame(`"op":"mailbox-open","requestId":"mo-empty-org","authorityServerPublic":"` + authPub + `","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"","uid":"sub-1"},"ciphertext":"` + ct + `"`),
		vFrame(`"op":"mailbox-open","requestId":"mo-extra-orgid","authorityServerPublic":"` + authPub + `","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"` + orgUUID + `","orgId":"` + orgUUID + `","uid":"sub-1"},"ciphertext":"` + ct + `"`),
		vFrame(`"op":"mailbox-open","requestId":"mo-prefixed-uid","authorityServerPublic":"` + authPub + `","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"` + orgUUID + `","uid":"user:sub-1"},"ciphertext":"` + ct + `"`),
		vFrame(`"op":"mailbox-open","requestId":"mo-bad-pin","authorityServerPublic":"not-a-key","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"` + orgUUID + `","uid":"sub-1"},"ciphertext":"` + ct + `"`),
	}
	for _, line := range invalid {
		if _, err := ParseCommand([]byte(line)); err == nil || !IsProtocolError(err) {
			t.Fatalf("accepted invalid UUID mailbox command %s: %v", line, err)
		}
	}
}
