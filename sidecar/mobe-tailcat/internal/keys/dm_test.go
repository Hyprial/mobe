package keys

import (
	"bytes"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"strings"
	"testing"

	"go4.org/mem"
	"tailscale.com/types/key"
)

const bodyVector = "BQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUGBgYGBgYGBgYGBgbEWKSDDasWHqK6nYkiCjJzSmy1UdG4T0tR63foBxhdCsVV713ASQyhOmFhA3S8PiplmJZBUIAZKC9YjRYg9Wj5eRotU8ut1F4CdYMPJb3NJ5JsSfsrEs7TA8Ykqg7vX1yafA8RWZerp0G06hbnpjjia6kqgI5MdcOF"
const receiptVector = "BwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcICAgICAgICAgICAi7OqajpApe8idzkGdARrdsbtzRezuJwp5MN1YDDqoqxPRUNBxLFTxmE6ZxGO7ZWcsaxs1pxy9Y2DuR77CK3WL9CMTgOFP-C7cuLa3wYNhzRffFiHVNfrJORO1boQykFPwbK66lGSSLzciQTyHVxn5dZCmY4Oa2"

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
