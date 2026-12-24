package keys

import (
	"bytes"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"os"
	"strings"
	"testing"
	"testing/synctest"
	"time"

	"go4.org/mem"
	"tailscale.com/types/key"
)

const bodyVector = "BQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUGBgYGBgYGBgYGBgbEWKSDDasWHqK6nYkiCjJzSmy1UdG4T0tR63foBxhdCsVV713ASQyhOmFhA3S8PiplmJZBUIAZKC9YjRYg9Wj5eRotU8ut1F4CdYMPJb3NJ5JsSfsrEs7TA8Ykqg7vX1yafA8RWZerp0G06hbnpjjia6kqgI5MdcOF"
const receiptVector = "BwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcICAgICAgICAgICAi7OqajpApe8idzkGdARrdsbtzRezuJwp5MN1YDDqoqxPRUNBxLFTxmE6ZxGO7ZWcsaxs1pxy9Y2DuR77CK3WL9CMTgOFP-C7cuLa3wYNhzRffFiHVNfrJORO1boQykFPwbK66lGSSLzciQTyHVxn5dZCmY4Oa2"
const deviceMoveVector = "CgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoLCwsLCwsLCwsLCwsNSKQkzojl8xJfjY4QEz75t1M-6xPPvqIoEoNg8fsW403KsoD0zsbpXz-BNYDrs899kwiBjNW7sq_iL37pE8VJ_DV5RfAjA4-X-Q6mhmLlJObUHeOBLGoj5Nu5NWOu-UEEaDdjKr6k_VYsZHNRoaP9bmX5_QXroMHLPKhBlkOTAh8kcrPMY0FcWNoz71mvMF2-o8yUEAHwvQ5JY4x-e2fP_SHJKcoTqetmag"

func dmKeys(n byte) Material {
	node := func(b byte) key.NodePrivate { return key.NodePrivateFromRaw32(mem.B(bytes.Repeat([]byte{b}, 32))) }
	return Material{ClientPrivate: node(n), ServerPrivate: node(n + 1)}
}

func dmContext(self, peer Material, peerID, purpose string) DMContext {
	return DMContext{TailnetID: "tn", SpaceID: "org", Revision: "r1", TailnetRevision: 1, Purpose: purpose,
		SelfMasterPublic: self.ClientPublic().String(), SelfServerPublic: self.ServerPublic().String(),
		PeerDeviceID: peerID, PeerMasterPublic: peer.ClientPublic().String(), PeerServerPublic: peer.ServerPublic().String()}
}

func dmMessage(body []byte) DMMessage {
	hash := sha256.Sum256(body)
	return DMMessage{Binding: DMBinding{SenderUID: "u.a", RecipientUID: "u.b", SenderDeviceID: "a", RecipientDeviceID: "b",
		MessageID: "m", ConversationID: "c", Digest: hex.EncodeToString(hash[:])}, Payload: base64.RawURLEncoding.EncodeToString(body)}
}

func TestRosterVectors(t *testing.T) {
	data, err := os.ReadFile("../../../../contract/sidecar-tailcat/golden/org-roster-v1.json")
	var vectors []struct {
		Header                  RosterHeader
		Purpose, Plaintext, Box string
	}
	if err != nil || json.Unmarshal(data, &vectors) != nil || len(vectors) != 2 || vectors[0].Purpose != "request" || vectors[1].Purpose != "reply" {
		t.Fatal("missing roster vectors", err)
	}
	synctest.Test(t, func(t *testing.T) {
		devices := map[string]Material{"a": dmKeys(1), "b": dmKeys(3)}
		for _, v := range vectors {
			h := v.Header
			a, b := devices[h.FromDeviceID], devices[h.ToDeviceID]
			open := func(header RosterHeader, purpose, box string) (string, error) {
				return b.OpenRoster(h.ToDeviceID, a.ClientPublic().String(), a.ServerPublic().String(), header, purpose, box)
			}
			got, err := open(h, v.Purpose, v.Box)
			if err != nil || got != v.Plaintext {
				t.Fatal("independent vector", v.Purpose, err)
			}
			reject := func(header RosterHeader, purpose, box string) {
				t.Helper()
				if data, err := open(header, purpose, box); err == nil || data != "" {
					t.Fatal("altered frame accepted", purpose, header)
				}
			}
			for _, edit := range []func(*RosterHeader){
				func(h *RosterHeader) { h.V++ }, func(h *RosterHeader) { h.TailnetID += "!" },
				func(h *RosterHeader) { h.SpaceID += "!" }, func(h *RosterHeader) { h.FromDeviceID += "!" },
				func(h *RosterHeader) { h.ToDeviceID += "!" }, func(h *RosterHeader) { h.RequestID = strings.Repeat("1", 32) },
				func(h *RosterHeader) { h.IssuedAtMs++ }, func(h *RosterHeader) { h.ExpiresAtMs-- },
			} {
				altered := h
				edit(&altered)
				reject(altered, v.Purpose, v.Box)
			}
			reject(h, map[string]string{"request": "reply", "reply": "request"}[v.Purpose], v.Box)
			reject(h, v.Purpose, bodyVector)
			reject(h, v.Purpose, v.Box+"\n")
			if _, err := b.OpenRoster(h.ToDeviceID, a.ClientPublic().String(), dmKeys(5).ServerPublic().String(), h, v.Purpose, v.Box); err == nil {
				t.Fatal("wrong device key accepted")
			}
			raw, _ := base64.RawURLEncoding.DecodeString(v.Box)
			for _, i := range []int{0, 32, 44, len(raw) - 1} {
				raw[i] ^= 1
				reject(h, v.Purpose, base64.RawURLEncoding.EncodeToString(raw))
				raw[i] ^= 1
			}
		}
		time.Sleep(30 * time.Second)
		v := vectors[0]
		if _, err := devices["b"].OpenRoster("b", devices["a"].ClientPublic().String(), devices["a"].ServerPublic().String(), v.Header, v.Purpose, v.Box); err == nil {
			t.Fatal("expired frame accepted")
		}
	})
}

func TestRosterLimits(t *testing.T) {
	a, b := dmKeys(1), dmKeys(3)
	now := time.Now().UnixMilli()
	h := RosterHeader{1, "tn", "space", "a", "b", strings.Repeat("a", 32), now, now + 30000}
	for purpose, n := range map[string]int{"request": 16 << 10, "reply": 512 << 10} {
		seal := func(value string) (string, error) {
			return a.SealRoster("a", b.ClientPublic().String(), b.ServerPublic().String(), h, purpose, value)
		}
		payload := base64.RawURLEncoding.EncodeToString(make([]byte, n))
		box, err := seal(payload)
		if err != nil || !ValidRosterPayload(purpose, box, true) || !ValidRosterPayload(purpose, payload, false) {
			t.Fatal("maximum size", purpose, err)
		}
		if other, err := seal(payload); err != nil || other == box {
			t.Fatal("salt/nonce reuse", err)
		}
		if got, err := b.OpenRoster("b", a.ClientPublic().String(), a.ServerPublic().String(), h, purpose, box); err != nil || got != payload {
			t.Fatal("round trip", err)
		}
		if _, err := a.OpenRoster("a", b.ClientPublic().String(), b.ServerPublic().String(), h, purpose, box); err == nil {
			t.Fatal("reflection")
		}
		if ValidRosterPayload(purpose, base64.RawURLEncoding.EncodeToString(make([]byte, n+61)), true) {
			t.Fatal("oversize box")
		}
		for _, bad := range []string{"", "YQ=", "YR", "Y\nQ", base64.RawURLEncoding.EncodeToString(make([]byte, n+1))} {
			if got, err := seal(bad); err == nil || got != "" || ValidRosterPayload(purpose, bad, false) {
				t.Fatal("invalid payload")
			}
		}
	}
	for _, key := range []string{"", b.ClientPublic().String(), a.ServerPublic().String(), "nodekey:" + strings.Repeat("ff", 32), "nodekey:01" + strings.Repeat("00", 31)} {
		if _, err := a.SealRoster("a", b.ClientPublic().String(), key, h, "request", "YQ"); err == nil {
			t.Fatal("invalid peer key")
		}
	}
	if h.Valid("other", now) || !h.Valid("request", now-5000) || h.Valid("request", now-5001) || h.Valid("request", h.ExpiresAtMs) {
		t.Fatal("purpose or skew")
	}
	for _, delta := range []int64{0, -1, 30001} {
		bad := h
		bad.ExpiresAtMs = now + delta
		if bad.Valid("reply", now-1) {
			t.Fatal("bad lifetime")
		}
	}
	for _, id := range []string{strings.Repeat("a", 31), strings.Repeat("A", 32), strings.Repeat("g", 32)} {
		h.RequestID = id
		if h.Valid("request", now) {
			t.Fatal("invalid request id")
		}
	}
}

func TestDMVectors(t *testing.T) {
	a, b := dmKeys(1), dmKeys(3)
	for _, v := range []struct {
		from, to                      Material
		fromID, toID, purpose, vector string
	}{{a, b, "a", "b", "body", bodyVector}, {b, a, "b", "a", "receipt", receiptVector}} {
		t.Run(v.purpose, func(t *testing.T) {
			want := dmMessage([]byte("abc"))
			if v.purpose == "receipt" {
				want.Payload = ""
			}
			out := dmContext(v.from, v.to, v.toID, v.purpose)
			in := dmContext(v.to, v.from, v.fromID, v.purpose)
			first, err := v.from.SealDM(v.fromID, out, want)
			if err != nil {
				t.Fatal(err)
			}
			second, err := v.from.SealDM(v.fromID, out, want)
			if err != nil || first == second {
				t.Fatal("missing per-message randomness")
			}
			for _, box := range []string{v.vector, first, second} {
				got, err := v.to.OpenDM(v.toID, in, box)
				if err != nil || got != want {
					t.Fatal("message mismatch", err)
				}
				if _, err := v.from.OpenDM(v.fromID, out, box); err == nil {
					t.Error("accepted reflection")
				}
			}
		})
	}
}

func TestDMOpenRejects(t *testing.T) {
	a, b, other := dmKeys(1), dmKeys(3), dmKeys(5)
	in := dmContext(b, a, "a", "body")
	reject := func(self Material, device string, c DMContext, box string) {
		t.Helper()
		got, err := self.OpenDM(device, c, box)
		if err == nil || got != (DMMessage{}) || strings.Contains(err.Error(), "abc") || strings.Contains(err.Error(), box) && box != "" {
			t.Fatal("invalid input accepted or disclosed")
		}
	}
	reject(other, "b", dmContext(other, a, "a", "body"), bodyVector)
	reject(b, "other", in, bodyVector)
	reject(b, "b", in, receiptVector)
	for _, edit := range []func(*DMContext){
		func(c *DMContext) { c.Purpose = "receipt" },
		func(c *DMContext) { c.Purpose = "invite" },
		func(c *DMContext) { c.Revision = "r0" },
		func(c *DMContext) { c.TailnetRevision++ },
		func(c *DMContext) { c.TailnetID = "other" },
		func(c *DMContext) { c.SpaceID = "other" },
		func(c *DMContext) { c.PeerDeviceID = "other" },
		func(c *DMContext) { c.PeerMasterPublic = other.ClientPublic().String() },
		func(c *DMContext) { c.PeerServerPublic = other.ServerPublic().String() },
		func(c *DMContext) { c.SelfMasterPublic = other.ClientPublic().String() },
		func(c *DMContext) { c.SelfServerPublic = other.ServerPublic().String() },
	} {
		c := in
		edit(&c)
		reject(b, "b", c, bodyVector)
	}
	raw, err := base64.RawURLEncoding.DecodeString(bodyVector)
	if err != nil {
		t.Fatal(err)
	}
	for i := range raw {
		raw[i] ^= 1
		reject(b, "b", in, base64.RawURLEncoding.EncodeToString(raw))
		raw[i] ^= 1
	}
	for _, bad := range []string{"", bodyVector + "=", bodyVector + "\n", bodyVector[:len(bodyVector)-1], strings.Repeat("A", 1000001)} {
		reject(b, "b", in, bad)
	}
}

func TestDMSealRejects(t *testing.T) {
	a, b := dmKeys(1), dmKeys(3)
	out := dmContext(a, b, "b", "body")
	valid := dmMessage([]byte("abc"))
	for _, edit := range []func(*DMMessage){
		func(m *DMMessage) { m.Binding.SenderUID = "user:a" },
		func(m *DMMessage) { m.Binding.RecipientUID = "u." },
		func(m *DMMessage) { m.Binding.SenderUID = m.Binding.RecipientUID },
		func(m *DMMessage) { m.Binding.SenderDeviceID = "other" },
		func(m *DMMessage) { m.Binding.RecipientDeviceID = "other" },
		func(m *DMMessage) { m.Binding.MessageID = "" },
		func(m *DMMessage) { m.Binding.ConversationID = "" },
		func(m *DMMessage) { m.Binding.Digest = strings.Repeat("a", 64) },
		func(m *DMMessage) { m.Binding.Digest = strings.ToUpper(m.Binding.Digest) },
		func(m *DMMessage) { m.Payload = "" },
		func(m *DMMessage) { m.Payload = "YWJj=" },
		func(m *DMMessage) { m.Payload = "YW\nJj" },
		func(m *DMMessage) { *m = dmMessage([]byte("a")); m.Payload = "YR" },
		func(m *DMMessage) { *m = dmMessage(make([]byte, 720*1024+1)) },
	} {
		m := valid
		edit(&m)
		if box, err := a.SealDM("a", out, m); err == nil || box != "" {
			t.Fatal("invalid message sealed")
		}
	}
	for _, bad := range []string{"", out.SelfMasterPublic, out.PeerMasterPublic, "nodekey:" + strings.Repeat("00", 32), "nodekey:01" + strings.Repeat("00", 31), "nodekey:" + strings.Repeat("ff", 32)} {
		c := out
		c.PeerServerPublic = bad
		if _, err := a.SealDM("a", c, valid); err == nil {
			t.Fatal("invalid key accepted")
		}
	}
	if _, err := b.SealDM("b", dmContext(b, a, "a", "receipt"), valid); err == nil {
		t.Fatal("non-empty receipt payload")
	}
	if _, err := (Material{}).SealDM("a", out, valid); err == nil {
		t.Fatal("missing private keys")
	}
}

func TestDMMaxPayload(t *testing.T) {
	a, b := dmKeys(1), dmKeys(3)
	msg := dmMessage(bytes.Repeat([]byte{0, 255}, 360*1024))
	box, err := a.SealDM("a", dmContext(a, b, "b", "body"), msg)
	if err != nil || len(box) > 1000000 {
		t.Fatal("maximum body did not fit")
	}
	got, err := b.OpenDM("b", dmContext(b, a, "a", "body"), box)
	if err != nil || got != msg {
		t.Fatal("maximum binary body changed")
	}
}

func TestDMRejectsMalformedAuthenticatedPlaintext(t *testing.T) {
	a, b := dmKeys(1), dmKeys(3)
	binding := dmMessage([]byte("abc")).Binding
	reversed := binding
	reversed.SenderDeviceID, reversed.RecipientDeviceID = "b", "a"
	for _, tc := range []struct {
		purpose string
		plain   []byte
	}{
		{"body", []byte{0, 0, 0}},
		{"body", []byte{255, 255, 255, 255}},
		{"body", binding.encode()},
		{"body", append(binding.encode(), "xyz"...)},
		{"body", append(reversed.encode(), "abc"...)},
		{"receipt", reversed.encode()},
		{"receipt", append(binding.encode(), "abc"...)},
	} {
		self, peer, from, to := a, b, "a", "b"
		if tc.purpose == "receipt" {
			self, peer, from, to = b, a, "b", "a"
		}
		c := dmContext(self, peer, to, tc.purpose)
		salt := make([]byte, dmSaltSize)
		aead, err := self.dmAEAD(from, c, salt)
		if err != nil {
			t.Fatal(err)
		}
		ct := aead.Seal(salt, nil, tc.plain, c.aad(from, false))
		in := dmContext(peer, self, from, tc.purpose)
		got, err := peer.OpenDM(to, in, base64.RawURLEncoding.EncodeToString(ct))
		if err == nil || got != (DMMessage{}) {
			t.Fatal("released malformed authenticated plaintext")
		}
	}
}

func deviceMoveMessage() DMMessage {
	msg := dmMessage(bytes.Repeat([]byte{9}, 32))
	msg.Binding.RecipientUID = msg.Binding.SenderUID
	msg.Binding.MessageID, msg.Binding.ConversationID = "operation-1", "operation-1"
	return msg
}

func TestDMDeviceMoveRoundTrip(t *testing.T) {
	a, b := dmKeys(1), dmKeys(3)
	want := deviceMoveMessage()
	out, in := dmContext(a, b, "b", DeviceMove), dmContext(b, a, "a", DeviceMove)
	box, err := a.SealDM("a", out, want)
	if err != nil {
		t.Fatal(err)
	}
	for _, sealed := range []string{box, deviceMoveVector} {
		if got, err := b.OpenDM("b", in, sealed); err != nil || got != want {
			t.Fatal("key message changed", err)
		}
	}
	reject := func(name string, self Material, device string, c DMContext) {
		t.Helper()
		if got, err := self.OpenDM(device, c, box); err == nil || got != (DMMessage{}) {
			t.Error("accepted", name)
		}
	}
	other := dmKeys(5)
	reject("reflection", a, "a", out)
	reject("another device", other, "c", dmContext(other, a, "a", DeviceMove))
	for _, purpose := range []string{"body", "receipt"} {
		c := in
		c.Purpose = purpose
		reject(purpose, b, "b", c)
	}
	stale := in
	stale.Revision = "r0"
	reject("another roster", b, "b", stale)
	renamed := in
	renamed.PeerDeviceID = "c"
	reject("another source name", b, "b", renamed)
	reject("another target name", b, "c", in)
}

func TestDMDeviceMoveRejects(t *testing.T) {
	a, b := dmKeys(1), dmKeys(3)
	for name, edit := range map[string]func(*DMMessage){
		"two users":         func(m *DMMessage) { m.Binding.RecipientUID = "u.b" },
		"no operation":      func(m *DMMessage) { m.Binding.MessageID, m.Binding.ConversationID = "", "" },
		"two operations":    func(m *DMMessage) { m.Binding.ConversationID = "operation-2" },
		"another recipient": func(m *DMMessage) { m.Binding.RecipientDeviceID = "c" },
		"another sender":    func(m *DMMessage) { m.Binding.SenderDeviceID = "c" },
		"empty payload":     func(m *DMMessage) { m.Payload = "" },
		"digest of another": func(m *DMMessage) { m.Binding.Digest = strings.Repeat("a", 64) },
		"short payload": func(m *DMMessage) {
			short := dmMessage(make([]byte, 31))
			m.Payload, m.Binding.Digest = short.Payload, short.Binding.Digest
		},
		"payload is a body": func(m *DMMessage) {
			long := dmMessage(make([]byte, 33))
			m.Payload, m.Binding.Digest = long.Payload, long.Binding.Digest
		},
	} {
		msg := deviceMoveMessage()
		edit(&msg)
		if box, err := a.SealDM("a", dmContext(a, b, "b", DeviceMove), msg); err == nil || box != "" {
			t.Error("sealed", name)
		}
	}
}

func TestDMOldPurposesStillNeedTwoUsers(t *testing.T) {
	a, b := dmKeys(1), dmKeys(3)
	body := deviceMoveMessage()
	if box, err := a.SealDM("a", dmContext(a, b, "b", "body"), body); err == nil || box != "" {
		t.Error("body between devices of one user")
	}
	receipt := body
	receipt.Payload = ""
	if box, err := b.SealDM("b", dmContext(b, a, "a", "receipt"), receipt); err == nil || box != "" {
		t.Error("receipt between devices of one user")
	}
	for purpose, msg := range map[string]DMMessage{"body": body, "receipt": receipt} {
		if msg.Valid(purpose) {
			t.Error("valid", purpose)
		}
		self, peer, from, to := a, b, "a", "b"
		if purpose == "receipt" {
			self, peer, from, to = b, a, "b", "a"
		}
		c := dmContext(self, peer, to, purpose)
		salt := make([]byte, dmSaltSize)
		aead, err := self.dmAEAD(from, c, salt)
		if err != nil {
			t.Fatal(err)
		}
		plain := msg.Binding.encode()
		if purpose == "body" {
			plain = append(plain, bytes.Repeat([]byte{9}, 32)...)
		}
		ct := aead.Seal(salt, nil, plain, c.aad(from, false))
		got, err := peer.OpenDM(to, dmContext(peer, self, from, purpose), base64.RawURLEncoding.EncodeToString(ct))
		if err == nil || got != (DMMessage{}) {
			t.Error("opened", purpose, "between devices of one user")
		}
	}
}
