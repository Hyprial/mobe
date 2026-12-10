package proto

import (
	"fmt"
	"testing"
)

func TestTransportDiagnosticContract(t *testing.T) {
	for _, data := range []string{
		`{"stage":"derp","cause":"proxy-rejected","proxy":"configured"}`,
		`{"stage":"control","cause":"deadline-exceeded","proxy":"not-configured"}`,
	} {
		line := fmt.Sprintf(`{"v":7,"event":"error","op":"invite-redeem","requestId":"r","code":"AUTHORITY_UNREACHABLE","message":"safe","data":%s}`, data)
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
		line := fmt.Sprintf(`{"v":7,"event":"error","op":"invite-redeem","requestId":"r","code":"AUTHORITY_UNREACHABLE","message":"safe","data":%s}`, data)
		if _, err := ParseEvent([]byte(line)); err == nil {
			t.Fatal("invalid diagnostic accepted")
		}
	}
}

func TestV7MembershipContract(t *testing.T) {
	valid := []string{`{"v":7,"op":"roster-fetch","requestId":"r","params":{"tailnetId":"org-space"}}`, `{"v":7,"op":"up","requestId":"up","keyFile":"/tmp/key","addressFile":"/tmp/address","membershipStore":"/tmp/tailnet/membership.json","owner":"owner","deviceId":"device","inboundTarget":"unix:/tmp/private/zenoh.sock"}`}
	for _, line := range valid {
		if _, err := ParseCommand([]byte(line)); err != nil {
			t.Fatal(err)
		}
	}
	invalid := []string{`{"v":5,"op":"status"}`, `{"v":6,"op":"status"}`, `{"v":7,"op":"allow","keys":[],"allowAny":false}`, `{"v":7,"op":"roster-fetch","params":{"tailnetId":"org-space"}}`, `{"v":7,"op":"membership-status","requestId":"r","params":{"tailnetId":"one","tailnetId":"two"}}`, `{"v":7,"op":"expose","port":80,"target":"unix:/tmp/private/socket","proxyProtocol":"v2","admission":"any"}`}
	for _, line := range invalid {
		if _, err := ParseCommand([]byte(line)); err == nil {
			t.Fatalf("accepted %s", line)
		}
	}
}

func TestV7InviteV3AndMemberAdmitContract(t *testing.T) {
	validCmds := []string{
		`{"v":7,"op":"invite-create","requestId":"inv","params":{"operationId":"op-1","tailnetId":"org-space","spaceId":"sub-space","expiresAtMs":1793076000000}}`,
	}
	for _, line := range validCmds {
		if _, err := ParseCommand([]byte(line)); err != nil {
			t.Fatalf("rejected valid command %s: %v", line, err)
		}
	}
	invalidCmds := []string{
		`{"v":7,"op":"invite-create","requestId":"inv","params":{"operationId":"op-1","tailnetId":"org-space","owner":"bob","expiresAtMs":1793076000000}}`,
		`{"v":7,"op":"invite-create","requestId":"inv","params":{"operationId":"op-1","tailnetId":"org-space","spaceId":"","expiresAtMs":1793076000000}}`,
		`{"v":7,"op":"invite-create","requestId":"inv","params":{"operationId":"op-1","tailnetId":"org-space","expiresAtMs":1793076000000}}`,
	}
	for _, line := range invalidCmds {
		if _, err := ParseCommand([]byte(line)); err == nil {
			t.Fatalf("accepted invalid command %s", line)
		}
	}

	peer := "nodekey:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
	validEvents := []string{
		`{"v":7,"event":"org-member-admit","requestId":"admit-1","data":{"tailnetId":"root","spaceId":"sub","inviteId":"inv-1","owner":"user:bob","deviceId":"dev-1","peer":"` + peer + `"}}`,
	}
	for _, line := range validEvents {
		if _, err := ParseEvent([]byte(line)); err != nil {
			t.Fatalf("rejected valid event %s: %v", line, err)
		}
	}
	invalidEvents := []string{
		`{"v":7,"event":"org-member-admit","data":{"tailnetId":"root","spaceId":"sub","inviteId":"inv-1","owner":"user:bob","deviceId":"dev-1","peer":"` + peer + `"}}`,
		`{"v":7,"event":"org-member-admit","requestId":"admit-1","data":{"tailnetId":"root","spaceId":"sub","inviteId":"inv-1","owner":"user:bob","deviceId":"dev-1","peer":"not-a-key"}}`,
		`{"v":7,"event":"org-member-admit","requestId":"admit-1","data":{"tailnetId":"root","spaceId":"sub","inviteId":"inv-1","owner":"user:bob","deviceId":"dev-1"}}`,
		`{"v":7,"event":"org-member-admit","requestId":"admit-1","data":{"tailnetId":"root","spaceId":"sub","inviteId":"inv-1","owner":"user:bob","deviceId":"dev-1","peer":"` + peer + `","extra":"x"}}`,
	}
	for _, line := range invalidEvents {
		if _, err := ParseEvent([]byte(line)); err == nil {
			t.Fatalf("accepted invalid event %s", line)
		}
	}
}

func TestV7BoundInviteAndMailboxContract(t *testing.T) {
	peer := "nodekey:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
	authPub := "nodekey:fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"

	validCmds := []string{
		`{"v":7,"op":"invite-create","requestId":"inv-b","params":{"operationId":"op-1","tailnetId":"org-space","spaceId":"org-space","expiresAtMs":1793076000000,"boundOwner":"bob","boundSubject":"sub-oidc-9876","boundClientPublic":"` + peer + `"}}`,
		`{"v":7,"op":"invite-create","requestId":"inv-prefixed-owner","params":{"operationId":"op-2","tailnetId":"org-space","spaceId":"org-space","expiresAtMs":1793076000000,"boundOwner":"user:张伟","boundSubject":"sub-oidc-9876","boundClientPublic":"` + peer + `"}}`,
		`{"v":7,"op":"mailbox-seal","requestId":"ms-1","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"acme","uid":"sub-oidc-9876","owner":"bob","devicePublicKey":"` + peer + `","expiresAtMs":1793076000000},"payload":"placeholder-payload"}`,
		`{"v":7,"op":"mailbox-seal","requestId":"ms-prefixed-owner","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"acme","uid":"sub-oidc-9876","owner":"user:张伟","devicePublicKey":"` + peer + `","expiresAtMs":1793076000000},"payload":"placeholder-payload"}`,
		`{"v":7,"op":"mailbox-open","requestId":"mo-1","authorityServerPublic":"` + authPub + `","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"acme","uid":"sub-oidc-9876"},"ciphertext":"QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo0NTY3ODkwMTIzNDU2Nzg5MA"}`,
	}
	for _, line := range validCmds {
		if _, err := ParseCommand([]byte(line)); err != nil {
			t.Fatalf("rejected valid command %s: %v", line, err)
		}
	}

	invalidCmds := []string{
		`{"v":7,"op":"invite-create","requestId":"inv-half-1","params":{"operationId":"op-1","tailnetId":"org-space","spaceId":"org-space","expiresAtMs":1793076000000,"boundOwner":"bob"}}`,
		`{"v":7,"op":"invite-create","requestId":"inv-half-2","params":{"operationId":"op-1","tailnetId":"org-space","spaceId":"org-space","expiresAtMs":1793076000000,"boundOwner":"bob","boundClientPublic":"` + peer + `"}}`,
		`{"v":7,"op":"invite-create","requestId":"inv-prefixed","params":{"operationId":"op-1","tailnetId":"org-space","spaceId":"org-space","expiresAtMs":1793076000000,"boundOwner":"bob","boundSubject":"user:sub-1","boundClientPublic":"` + peer + `"}}`,
		`{"v":7,"op":"mailbox-seal","requestId":"ms-bad-uid","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"acme","uid":"user:sub-1","owner":"bob","devicePublicKey":"` + peer + `","expiresAtMs":1793076000000},"payload":"p"}`,
		`{"v":7,"op":"mailbox-seal","requestId":"ms-missing-owner","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"acme","uid":"sub-1","devicePublicKey":"` + peer + `","expiresAtMs":1793076000000},"payload":"p"}`,
		`{"v":7,"op":"mailbox-seal","requestId":"ms-extra","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"acme","uid":"sub-1","owner":"bob","devicePublicKey":"` + peer + `","expiresAtMs":1793076000000,"extra":1},"payload":"p"}`,
		`{"v":7,"op":"mailbox-open","requestId":"mo-bad-auth","authorityServerPublic":"not-a-key","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"acme","uid":"sub-1"},"ciphertext":"QUJD"}`,
		`{"v":7,"op":"mailbox-open","requestId":"mo-pad","authorityServerPublic":"` + authPub + `","binding":{"requestId":"req-1","mailboxId":"mb-1","org":"acme","uid":"sub-1"},"ciphertext":"QUJD="}`,
		`{"v":7,"op":"join-request","requestId":"no-remote","params":{"operationId":"op-1","tailnetId":"org-space","org":"acme","authorityServerPublic":"` + authPub + `"}}`,
	}
	for _, line := range invalidCmds {
		if _, err := ParseCommand([]byte(line)); err == nil {
			t.Fatalf("accepted invalid command %s", line)
		}
	}

	validEvents := []string{
		`{"v":7,"event":"mailbox-sealed","requestId":"ms-1","authorityServerPublic":"` + authPub + `","ciphertext":"QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo0NTY3ODkwMTIzNDU2Nzg5MA"}`,
		`{"v":7,"event":"mailbox-opened","requestId":"mo-1","expiresAtMs":1793076000000,"payload":"placeholder-payload"}`,
	}
	for _, line := range validEvents {
		if _, err := ParseEvent([]byte(line)); err != nil {
			t.Fatalf("rejected valid event %s: %v", line, err)
		}
	}

	invalidEvents := []string{
		`{"v":7,"event":"mailbox-sealed","authorityServerPublic":"` + authPub + `","ciphertext":"QUJD"}`,
		`{"v":7,"event":"mailbox-sealed","requestId":"ms-1","authorityServerPublic":"bad","ciphertext":"QUJD"}`,
		`{"v":7,"event":"mailbox-sealed","requestId":"ms-1","authorityServerPublic":"` + authPub + `","ciphertext":"QUJD","payload":"leak"}`,
		`{"v":7,"event":"mailbox-opened","requestId":"mo-1","expiresAtMs":0,"payload":"p"}`,
		`{"v":7,"event":"mailbox-opened","requestId":"mo-1","expiresAtMs":1793076000000,"payload":""}`,
		`{"v":7,"event":"mailbox-opened","requestId":"mo-1","expiresAtMs":1793076000000,"payload":"p","ciphertext":"leak"}`,
	}
	for _, line := range invalidEvents {
		if _, err := ParseEvent([]byte(line)); err == nil {
			t.Fatalf("accepted invalid event %s", line)
		}
	}
}
