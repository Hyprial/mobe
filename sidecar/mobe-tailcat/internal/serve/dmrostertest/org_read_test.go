package dmrostertest

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/labrelay"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/proto"
)

func TestOrgReadLocal(t *testing.T) {
	relay := labrelay.Start(t)
	a, b := launch(t, relay, "founder", t.TempDir(), ""), launch(t, relay, "joiner", t.TempDir(), "")
	a.found()
	a.admit(b)
	key := handed(a, 1)
	a.waitKeys(key)
	params := map[string]string{"tailnetId": "root", "spaceId": "root"}
	var evidence struct {
		Role        string                    `json:"role"`
		Authority   membership.Authority      `json:"authority"`
		Members     []membership.Member       `json:"members"`
		Query       *membership.DMRosterQuery `json:"query"`
		SigningKeys []membership.SigningKey   `json:"signingKeys"`
		Lease       *int                      `json:"leaseRemainingSeconds"`
		Revision    uint64                    `json:"revision"`
	}
	for _, p := range []*process{a, b} {
		event := p.ask("org-roster-evidence", params)
		line, err := json.Marshal(event)
		if err != nil || event.Event != "membership-result" || event.Op != "org-roster-evidence" {
			t.Fatal("evidence event", err, event.Code)
		}
		if _, err := proto.ParseEvent(line); err != nil {
			t.Fatal("unreadable evidence", err)
		}
		for _, replacement := range []string{`"address":"secret","role":`, `"role":"other","role":`} {
			if _, err := proto.ParseEvent(bytes.Replace(line, []byte(`"role":`), []byte(replacement), 1)); err == nil {
				t.Fatal("accepted malformed evidence")
			}
		}
		data := event.Data
		pin := a.self
		pin.Address, pin.ControlPort = "", 0
		if bytes.Contains(data, []byte(`"token"`)) || bytes.Contains(data, []byte(`"address"`)) || bytes.Contains(data, []byte("Private")) || json.Unmarshal(data, &evidence) != nil || len(evidence.Members) != 2 || evidence.Authority != pin {
			t.Fatal("incomplete or unsafe evidence")
		}
		if p == a && (evidence.Role != "authority" || evidence.Lease != nil || evidence.Query == nil || len(evidence.Query.Grants) != 1 || len(evidence.SigningKeys) != 1 || evidence.SigningKeys[0] != key) {
			t.Fatal("missing authority publication inputs")
		}
		if p == b && (evidence.Role != "member" || evidence.Lease == nil || *evidence.Lease <= 0 || bytes.Contains(data, []byte(`"grants"`))) {
			t.Fatal("incorrect member evidence")
		}
	}
	for _, direction := range []struct {
		purpose  string
		from, to *process
		limit    int
	}{{"request", b, a, 16 << 10}, {"reply", a, b, 512 << 10}} {
		now := time.Now().UnixMilli()
		h := map[string]any{"v": 1, "tailnetId": "root", "spaceId": "root", "fromDeviceId": direction.from.self.DeviceID, "toDeviceId": direction.to.self.DeviceID, "requestId": strings.Repeat("a", 32), "issuedAtMs": now, "expiresAtMs": now + 30000}
		body := base64.RawURLEncoding.EncodeToString(make([]byte, direction.limit))
		p := map[string]any{"purpose": direction.purpose, "header": h, "plaintext": body}
		if direction.purpose == "reply" {
			h["spaceId"] = "unbound"
			if got := a.ask("org-roster-seal", p); got.Code != "MEMBER_UNKNOWN" {
				t.Fatal("unbound space", got.Code)
			}
			h["spaceId"] = "root"
		}
		var sealed struct {
			Box string `json:"box"`
		}
		if json.Unmarshal(direction.from.must("org-roster-seal", p), &sealed) != nil || sealed.Box == "" {
			t.Fatal("no box")
		}
		p["plaintext"] = base64.RawURLEncoding.EncodeToString(make([]byte, direction.limit+1))
		if direction.from.ask("org-roster-seal", p).Event != "error" {
			t.Fatal("oversize plaintext")
		}
		delete(p, "plaintext")
		p["box"] = sealed.Box
		var opened struct {
			Plaintext string `json:"plaintext"`
		}
		if json.Unmarshal(direction.to.must("org-roster-open", p), &opened) != nil || opened.Plaintext != body {
			t.Fatal("wrong plaintext")
		}
		for k, v := range map[string]any{"spaceId": "other", "fromDeviceId": "third", "toDeviceId": "third", "issuedAtMs": now + 1, "requestId": strings.Repeat("b", 32)} {
			old := h[k]
			h[k] = v
			if direction.to.ask("org-roster-open", p).Event != "error" {
				t.Fatal(k)
			}
			h[k] = old
		}
		if direction.from.ask("org-roster-open", p).Event != "error" {
			t.Fatal("wrong endpoint")
		}
		if direction.purpose == "reply" {
			a.must("member-revoke", membership.RevokeParams{OperationID: "revoke", TailnetID: "root", DeviceIDs: []string{b.self.DeviceID}, ExpectedRevision: evidence.Revision, Confirmed: true, Reason: "test"})
			delete(p, "box")
			p["plaintext"] = body
			if a.ask("org-roster-seal", p).Code != "MEMBER_REVOKED" {
				t.Fatal("revocation not enforced")
			}
		}
	}
}

func TestOrgReadLocalOnly(t *testing.T) {
	for _, op := range []string{"org-roster-evidence", "org-roster-seal", "org-roster-open"} {
		line := []byte(`{"v":8,"op":"` + op + `","requestId":"e","params":{"tailnetId":"root","spaceId":"root"}}`)
		if membership.IsOp(op) {
			t.Fatal("admitted to remote dispatcher", op)
		}
		if _, err := membership.Parse(line, true); err == nil {
			t.Fatal("remote command", op)
		}
		_, err := proto.ParseCommand(line)
		if (err == nil) != (op == "org-roster-evidence") {
			t.Fatal(op, err)
		}
		for _, extra := range []string{`"sender":{},`, `"masterPublic":"forged",`, `"spaceId":"other",`, `"SpaceId":"other",`} {
			if _, err := proto.ParseCommand(bytes.Replace(line, []byte(`"tailnetId"`), []byte(extra+`"tailnetId"`), 1)); err == nil {
				t.Fatal(extra)
			}
		}
	}
}
