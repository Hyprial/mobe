package proto

import (
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"slices"
	"strings"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
)

func TestDecisionCapabilities(t *testing.T) {
	live := Hello("sidecar", "engine")
	if live.V != 8 || !slices.Contains(live.Capabilities, "tailnet-control-v2") || slices.Contains(live.Capabilities, "tailnet-control-v1") {
		t.Fatal("expected v8 and control v2")
	}
}

func TestTransportDiagnosticContract(t *testing.T) {
	for _, data := range []string{
		`{"stage":"derp","cause":"proxy-rejected","proxy":"configured"}`,
		`{"stage":"control","cause":"deadline-exceeded","proxy":"not-configured"}`,
	} {
		line := vFrame(`"event":"error","op":"invite-redeem","requestId":"r","code":"AUTHORITY_UNREACHABLE","message":"safe","data":` + data)
		if _, err := ParseEvent([]byte(line)); err != nil {
			t.Fatal(err)
		}
	}
	for _, data := range []string{
		`{"stage":"derp","cause":"secret","proxy":"configured"}`,
		`{"stage":"derp","cause":"proxy-rejected","proxy":"configured","url":"secret"}`,
		`{"stage":"derp","cause":"proxy-rejected"}`,
		`null`,
	} {
		line := vFrame(`"event":"error","op":"invite-redeem","requestId":"r","code":"AUTHORITY_UNREACHABLE","message":"safe","data":` + data)
		if _, err := ParseEvent([]byte(line)); err == nil {
			t.Fatal("invalid diagnostic accepted")
		}
	}
}

func TestV8MembershipContract(t *testing.T) {
	valid := []string{
		vFrame(`"op":"roster-fetch","requestId":"r","params":{"tailnetId":"org-space"}`),
		vFrame(`"op":"up","requestId":"up","keyFile":"/tmp/key","addressFile":"/tmp/address","membershipStore":"/tmp/tailnet/membership.json","owner":"owner","deviceId":"device","inboundTarget":"unix:/tmp/private/zenoh.sock"`),
	}
	for _, line := range valid {
		if _, err := ParseCommand([]byte(line)); err != nil {
			t.Fatal(err)
		}
	}
	invalid := []string{
		`{"v":5,"op":"status"}`,
		`{"v":6,"op":"status"}`,
		vFrame(`"op":"allow","keys":[],"allowAny":false`),
		vFrame(`"op":"roster-fetch","params":{"tailnetId":"org-space"}`),
		vFrame(`"op":"membership-status","requestId":"r","params":{"tailnetId":"one","tailnetId":"two"}`),
		vFrame(`"op":"expose","port":80,"target":"unix:/tmp/private/socket","proxyProtocol":"v2","admission":"any"`),
	}
	for _, line := range invalid {
		if _, err := ParseCommand([]byte(line)); err == nil {
			t.Fatalf("accepted %s", line)
		}
	}
}

func TestV8InviteV3AndMemberAdmitContract(t *testing.T) {
	validCmds := []string{
		vFrame(`"op":"invite-create","requestId":"inv","params":{"operationId":"op-1","tailnetId":"org-space","spaceId":"sub-space","expiresAtMs":1793076000000}`),
	}
	for _, line := range validCmds {
		if _, err := ParseCommand([]byte(line)); err != nil {
			t.Fatalf("rejected valid command %s: %v", line, err)
		}
	}
	invalidCmds := []string{
		vFrame(`"op":"invite-create","requestId":"inv","params":{"operationId":"op-1","tailnetId":"org-space","owner":"bob","expiresAtMs":1793076000000}`),
		vFrame(`"op":"invite-create","requestId":"inv","params":{"operationId":"op-1","tailnetId":"org-space","spaceId":"","expiresAtMs":1793076000000}`),
		vFrame(`"op":"invite-create","requestId":"inv","params":{"operationId":"op-1","tailnetId":"org-space","expiresAtMs":1793076000000}`),
	}
	for _, line := range invalidCmds {
		if _, err := ParseCommand([]byte(line)); err == nil {
			t.Fatalf("accepted invalid command %s", line)
		}
	}

	peer := "nodekey:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
	invalidEvents := []string{
		vFrame(`"event":"org-member-admit","requestId":"admit-1","data":{"tailnetId":"root","spaceId":"sub","inviteId":"inv-1","owner":"user:bob","deviceId":"dev-1","peer":"` + peer + `"}`),
		vFrame(`"event":"org-member-admit","data":{"tailnetId":"root","spaceId":"sub","inviteId":"inv-1","owner":"user:bob","deviceId":"dev-1","peer":"` + peer + `"}`),
		vFrame(`"event":"org-member-admit","requestId":"admit-1","data":{"tailnetId":"root","spaceId":"sub","inviteId":"inv-1","owner":"user:bob","deviceId":"dev-1","peer":"not-a-key"}`),
		vFrame(`"event":"org-member-admit","requestId":"admit-1","data":{"tailnetId":"root","spaceId":"sub","inviteId":"inv-1","owner":"user:bob","deviceId":"dev-1"}`),
		vFrame(`"event":"org-member-admit","requestId":"admit-1","data":{"tailnetId":"root","spaceId":"sub","inviteId":"inv-1","owner":"user:bob","deviceId":"dev-1","peer":"` + peer + `","extra":"x"}`),
	}
	for _, line := range invalidEvents {
		if _, err := ParseEvent([]byte(line)); err == nil {
			t.Fatalf("accepted invalid event %s", line)
		}
	}
}

func TestV8BoundInviteAndMailboxContract(t *testing.T) {
	peer := "nodekey:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
	authPub := "nodekey:fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"

	validCmds := []string{
		vFrame(`"op":"invite-create","requestId":"inv-b","params":{"operationId":"op-1","tailnetId":"org-space","spaceId":"org-space","expiresAtMs":1793076000000,"boundOwner":"bob","boundSubject":"sub-oidc-9876","boundClientPublic":"` + peer + `"}`),
		vFrame(`"op":"invite-create","requestId":"inv-prefixed-owner","params":{"operationId":"op-2","tailnetId":"org-space","spaceId":"org-space","expiresAtMs":1793076000000,"boundOwner":"user:张伟","boundSubject":"sub-oidc-9876","boundClientPublic":"` + peer + `"}`),
		vFrame(`"op":"mailbox-seal","requestId":"ms-1","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"acme","uid":"sub-oidc-9876","owner":"bob","devicePublicKey":"` + peer + `","expiresAtMs":1793076000000},"payload":"placeholder-payload"`),
		vFrame(`"op":"mailbox-seal","requestId":"ms-prefixed-owner","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"acme","uid":"sub-oidc-9876","owner":"user:张伟","devicePublicKey":"` + peer + `","expiresAtMs":1793076000000},"payload":"placeholder-payload"`),
		vFrame(`"op":"mailbox-open","requestId":"mo-1","authorityServerPublic":"` + authPub + `","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"acme","uid":"sub-oidc-9876"},"ciphertext":"QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo0NTY3ODkwMTIzNDU2Nzg5MA"`),
	}
	for _, line := range validCmds {
		if _, err := ParseCommand([]byte(line)); err != nil {
			t.Fatalf("rejected valid command %s: %v", line, err)
		}
	}

	invalidCmds := []string{
		vFrame(`"op":"invite-create","requestId":"inv-half-1","params":{"operationId":"op-1","tailnetId":"org-space","spaceId":"org-space","expiresAtMs":1793076000000,"boundOwner":"bob"}`),
		vFrame(`"op":"invite-create","requestId":"inv-half-2","params":{"operationId":"op-1","tailnetId":"org-space","spaceId":"org-space","expiresAtMs":1793076000000,"boundOwner":"bob","boundClientPublic":"` + peer + `"}`),
		vFrame(`"op":"invite-create","requestId":"inv-prefixed","params":{"operationId":"op-1","tailnetId":"org-space","spaceId":"org-space","expiresAtMs":1793076000000,"boundOwner":"bob","boundSubject":"user:sub-1","boundClientPublic":"` + peer + `"}`),
		vFrame(`"op":"mailbox-seal","requestId":"ms-bad-uid","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"acme","uid":"user:sub-1","owner":"bob","devicePublicKey":"` + peer + `","expiresAtMs":1793076000000},"payload":"p"`),
		vFrame(`"op":"mailbox-seal","requestId":"ms-missing-owner","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"acme","uid":"sub-1","devicePublicKey":"` + peer + `","expiresAtMs":1793076000000},"payload":"p"`),
		vFrame(`"op":"mailbox-seal","requestId":"ms-extra","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"acme","uid":"sub-1","owner":"bob","devicePublicKey":"` + peer + `","expiresAtMs":1793076000000,"extra":1},"payload":"p"`),
		vFrame(`"op":"mailbox-open","requestId":"mo-bad-auth","authorityServerPublic":"not-a-key","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"acme","uid":"sub-1"},"ciphertext":"QUJD"`),
		vFrame(`"op":"mailbox-open","requestId":"mo-pad","authorityServerPublic":"` + authPub + `","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"acme","uid":"sub-1"},"ciphertext":"QUJD="`),
		vFrame(`"op":"join-request","requestId":"no-remote","params":{"operationId":"op-1","tailnetId":"org-space","org":"acme","authorityServerPublic":"` + authPub + `"}`),
	}
	for _, line := range invalidCmds {
		if _, err := ParseCommand([]byte(line)); err == nil {
			t.Fatalf("accepted invalid command %s", line)
		}
	}

	validEvents := []string{
		vFrame(`"event":"mailbox-sealed","requestId":"ms-1","authorityServerPublic":"` + authPub + `","ciphertext":"QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo0NTY3ODkwMTIzNDU2Nzg5MA"`),
		vFrame(`"event":"mailbox-opened","requestId":"mo-1","expiresAtMs":1793076000000,"payload":"placeholder-payload"`),
	}
	for _, line := range validEvents {
		if _, err := ParseEvent([]byte(line)); err != nil {
			t.Fatalf("rejected valid event %s: %v", line, err)
		}
	}

	invalidEvents := []string{
		vFrame(`"event":"mailbox-sealed","authorityServerPublic":"` + authPub + `","ciphertext":"QUJD"`),
		vFrame(`"event":"mailbox-sealed","requestId":"ms-1","authorityServerPublic":"bad","ciphertext":"QUJD"`),
		vFrame(`"event":"mailbox-sealed","requestId":"ms-1","authorityServerPublic":"` + authPub + `","ciphertext":"QUJD","payload":"leak"`),
		vFrame(`"event":"mailbox-opened","requestId":"mo-1","expiresAtMs":0,"payload":"p"`),
		vFrame(`"event":"mailbox-opened","requestId":"mo-1","expiresAtMs":1793076000000,"payload":""`),
		vFrame(`"event":"mailbox-opened","requestId":"mo-1","expiresAtMs":1793076000000,"payload":"p","ciphertext":"leak"`),
	}
	for _, line := range invalidEvents {
		if _, err := ParseEvent([]byte(line)); err == nil {
			t.Fatalf("accepted invalid event %s", line)
		}
	}
}

func TestDMStdioOnly(t *testing.T) {
	key := func(s string) string { return "nodekey:" + strings.Repeat(s, 32) }
	scope := `"tailnetId":"tn","spaceId":"org","revision":"r1","tailnetRevision":1,"purpose":"body","peerDeviceId":"b","selfMasterPublic":"` + key("11") + `","selfServerPublic":"` + key("22") + `","peerMasterPublic":"` + key("33") + `","peerServerPublic":"` + key("44") + `"`
	message := `"binding":{"senderUid":"u.a","recipientUid":"u.b","senderDeviceId":"a","recipientDeviceId":"b","messageId":"m","conversationId":"c","digest":"ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"},"payload":"YWJj"`
	box := `"ciphertext":"` + strings.Repeat("A", 256) + `"`
	seal := vFrame(`"op":"dm-seal","requestId":"s","params":{` + scope + "," + message + "}")
	open := vFrame(`"op":"dm-open","requestId":"o","params":{` + scope + "," + box + "}")
	for _, line := range []string{seal, open} {
		if _, err := ParseCommand([]byte(line)); err != nil {
			t.Fatal(err)
		}
		if _, err := membership.Parse([]byte(strings.Replace(line, `"v":8`, `"v":2`, 1)), true); err == nil {
			t.Fatal("peer control accepted local crypto operation")
		}
	}
	for _, edit := range [][2]string{
		{`"v":8`, `"v":7`}, {`"requestId":"s"`, `"requestId":""`},
		{`"params":`, `"sender":null,"params":`}, {`"purpose":"body"`, `"purpose":"other"`},
		{`"revision":"r1"`, `"revision":""`}, {`"tailnetRevision":1`, `"tailnetRevision":0`},
		{`"tailnetRevision":1`, `"tailnetRevision":9007199254740992`},
		{`"spaceId":"org"`, `"spaceId":"org","owner":"a"`}, {`"spaceId":"org"`, `"spaceId":"org","SpaceId":"org"`},
		{`"senderUid":`, `"senderUid":"u.other","senderUid":`}, {`"senderUid":`, `"SenderUid":`},
		{`"senderUid":`, `"owner":"a","senderUid":`}, {`"payload":"YWJj"`, `"payload":null`},
		{`"payload":"YWJj"`, `"payload":"YWJj",` + box}, {`"payload":"YWJj"`, `"payload":"YWJj="`},
		{`"selfMasterPublic":"` + key("11") + `",`, ""}, {key("44"), "invalid"},
	} {
		bad := strings.Replace(seal, edit[0], edit[1], 1)
		if _, err := ParseCommand([]byte(bad)); err == nil || bad == seal {
			t.Errorf("failed to reject edit %q", edit[0])
		}
	}
	if _, err := ParseCommand([]byte(strings.Replace(open, box, box+","+message, 1))); err == nil {
		t.Error("open accepted unauthenticated binding")
	}
	for op, data := range map[string]string{"dm-seal": box, "dm-open": message} {
		line := vFrame(`"event":"membership-result","requestId":"r","op":"` + op + `","data":{` + data + "}")
		if _, err := ParseEvent([]byte(line)); err != nil {
			t.Fatal(err)
		}
		for _, extra := range []string{`"owner":"a"`, `"Payload":""`} {
			if _, err := ParseEvent([]byte(strings.Replace(line, data, data+","+extra, 1))); err == nil {
				t.Error("result accepted extra data")
			}
		}
	}
}

func TestDMDeviceMoveFrames(t *testing.T) {
	key := func(s string) string { return "nodekey:" + strings.Repeat(s, 32) }
	digest := sha256.Sum256(make([]byte, 32))
	frame := func(purpose, recipient string) string {
		return vFrame(`"op":"dm-seal","requestId":"s","params":{"tailnetId":"tn","spaceId":"org","revision":"r1","tailnetRevision":1,"purpose":"` + purpose +
			`","peerDeviceId":"b","selfMasterPublic":"` + key("11") + `","selfServerPublic":"` + key("22") + `","peerMasterPublic":"` + key("33") + `","peerServerPublic":"` + key("44") + `",` + deviceMoveData(recipient, digest) + "}")
	}
	event := func(recipient string) string {
		return vFrame(`"event":"membership-result","requestId":"r","op":"dm-open","data":{` + deviceMoveData(recipient, digest) + "}")
	}
	if _, err := ParseCommand([]byte(frame("device-move", "u.a"))); err != nil {
		t.Fatal(err)
	}
	if _, err := ParseEvent([]byte(event("u.a"))); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{frame("device-move", "u.b"), frame("body", "u.a"), frame("receipt", "u.a"), frame("device-moved", "u.a")} {
		if _, err := ParseCommand([]byte(bad)); err == nil {
			t.Error("accepted", bad)
		}
	}
	oneUser := strings.Replace(event("u.a"), `"conversationId":"op"`, `"conversationId":"other"`, 1)
	if _, err := ParseEvent([]byte(oneUser)); err == nil || oneUser == event("u.a") {
		t.Error("accepted a body between devices of one user")
	}
}

func deviceMoveData(recipient string, digest [32]byte) string {
	return `"binding":{"senderUid":"u.a","recipientUid":"` + recipient + `","senderDeviceId":"a","recipientDeviceId":"b","messageId":"op","conversationId":"op","digest":"` +
		hex.EncodeToString(digest[:]) + `"},"payload":"` + base64.RawURLEncoding.EncodeToString(make([]byte, 32)) + `"`
}
