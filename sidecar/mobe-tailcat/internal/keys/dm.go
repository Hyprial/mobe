// The v8 local DM contract, framing and independent vectors are in contract/sidecar-tailcat/dm-seal.md.
// DeviceMove carries one 32-byte key between two devices of the same user. The other purposes still need two users.
package keys

import (
	"crypto/aes"
	"crypto/cipher"
	"crypto/ecdh"
	"crypto/hkdf"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"strconv"
	"strings"

	"tailscale.com/types/key"
)

const (
	maxDMBody  = 720 * 1024
	maxDMBox   = 1000000
	dmSaltSize = 32

	DeviceMove    = "device-move"
	deviceMoveKey = 32
)

var errDM = errors.New("invalid direct message")

type DMContext struct {
	TailnetID        string `json:"tailnetId"`
	SpaceID          string `json:"spaceId"`
	Revision         string `json:"revision"`
	TailnetRevision  uint64 `json:"tailnetRevision"`
	Purpose          string `json:"purpose"`
	PeerDeviceID     string `json:"peerDeviceId"`
	PeerMasterPublic string `json:"peerMasterPublic"`
	PeerServerPublic string `json:"peerServerPublic"`
	SelfMasterPublic string `json:"selfMasterPublic"`
	SelfServerPublic string `json:"selfServerPublic"`
}

type DMBinding struct {
	SenderUID         string `json:"senderUid"`
	RecipientUID      string `json:"recipientUid"`
	SenderDeviceID    string `json:"senderDeviceId"`
	RecipientDeviceID string `json:"recipientDeviceId"`
	MessageID         string `json:"messageId"`
	ConversationID    string `json:"conversationId"`
	Digest            string `json:"digest"`
}

type DMMessage struct {
	Binding DMBinding `json:"binding"`
	Payload string    `json:"payload"`
}

type DMBox struct {
	Ciphertext string `json:"ciphertext"`
}

func dmID(s string) bool {
	return validBoxID(s, 1024)
}

func (c DMContext) Valid() bool {
	if !dmID(c.TailnetID) || !dmID(c.SpaceID) || !dmID(c.Revision) || !dmID(c.PeerDeviceID) ||
		c.TailnetRevision == 0 || c.TailnetRevision > uint64(maxSafeJSONInt) || (c.Purpose != "body" && c.Purpose != "receipt" && c.Purpose != DeviceMove) {
		return false
	}
	return validDeviceKeys(c.SelfMasterPublic, c.SelfServerPublic, c.PeerMasterPublic, c.PeerServerPublic)
}

func validDeviceKeys(keys ...string) bool {
	seen := map[string]bool{}
	for _, s := range keys {
		pub, ok := parseNodePublicStrict(s)
		if !ok || seen[s] {
			return false
		}
		raw := pub.Raw32()
		if raw[31]&0x80 != 0 || (raw[31] == 0x7f && raw[0] >= 0xed && allFF(raw[1:31])) {
			return false
		}
		seen[s] = true
	}
	return true
}

func allFF(b []byte) bool {
	for _, v := range b {
		if v != 0xff {
			return false
		}
	}
	return true
}

func (b DMBinding) valid(purpose string, body []byte) bool {
	uid := func(s string) bool {
		return dmID(s) && strings.HasPrefix(s, "u.") && len(s) > 2 && strings.TrimSpace(s[2:]) == s[2:]
	}
	if !uid(b.SenderUID) || !uid(b.RecipientUID) || (b.SenderUID == b.RecipientUID) != (purpose == DeviceMove) ||
		!dmID(b.SenderDeviceID) || !dmID(b.RecipientDeviceID) || b.SenderDeviceID == b.RecipientDeviceID ||
		!dmID(b.MessageID) || !dmID(b.ConversationID) || len(b.Digest) != sha256.Size*2 {
		return false
	}
	if purpose == "receipt" {
		_, err := hex.DecodeString(b.Digest)
		return len(body) == 0 && err == nil && b.Digest == strings.ToLower(b.Digest)
	}
	digest := sha256.Sum256(body)
	if b.Digest != hex.EncodeToString(digest[:]) {
		return false
	}
	if purpose == DeviceMove {
		return len(body) == deviceMoveKey && b.ConversationID == b.MessageID
	}
	return purpose == "body" && len(body) > 0 && len(body) <= maxDMBody
}

func (b DMBinding) matches(from, to, purpose string) bool {
	if purpose == "receipt" {
		from, to = to, from
	}
	return b.SenderDeviceID == from && b.RecipientDeviceID == to
}

func dmDecode(s string, maxLen int) ([]byte, bool) {
	if len(s) > maxLen || strings.ContainsAny(s, "\r\n") {
		return nil, false
	}
	raw, err := base64.RawURLEncoding.Strict().DecodeString(s)
	return raw, err == nil
}

func (m DMMessage) Valid(purpose string) bool {
	body, ok := dmDecode(m.Payload, base64.RawURLEncoding.EncodedLen(maxDMBody))
	return ok && m.Binding.valid(purpose, body)
}

func (box DMBox) Valid() bool {
	raw, ok := dmDecode(box.Ciphertext, maxDMBox)
	return ok && len(raw) > dmSaltSize+28
}

func dmFields(fields ...string) []byte {
	var data []byte
	for _, v := range fields {
		data = binary.BigEndian.AppendUint32(data, uint32(len(v)))
		data = append(data, v...)
	}
	return data
}

func (b DMBinding) encode() []byte {
	return dmFields(b.SenderUID, b.RecipientUID, b.SenderDeviceID, b.RecipientDeviceID, b.MessageID, b.ConversationID, b.Digest)
}

func dmParse(data []byte) (DMBinding, []byte, bool) {
	var b DMBinding
	for _, v := range []*string{&b.SenderUID, &b.RecipientUID, &b.SenderDeviceID, &b.RecipientDeviceID, &b.MessageID, &b.ConversationID, &b.Digest} {
		if len(data) < 4 {
			return DMBinding{}, nil, false
		}
		size := binary.BigEndian.Uint32(data)
		data = data[4:]
		if size > 1024 || int(size) > len(data) {
			return DMBinding{}, nil, false
		}
		*v = string(data[:size])
		data = data[size:]
	}
	return b, data, true
}

func (c DMContext) aad(self string, opening bool) []byte {
	from := []string{self, c.SelfMasterPublic, c.SelfServerPublic}
	to := []string{c.PeerDeviceID, c.PeerMasterPublic, c.PeerServerPublic}
	if opening {
		from, to = to, from
	}
	data := dmFields(c.TailnetID, c.SpaceID, c.Revision, strconv.FormatUint(c.TailnetRevision, 10))
	data = append(data, dmFields(from...)...)
	return append(data, dmFields(to...)...)
}

func dmSecret(priv key.NodePrivate, peer string) ([]byte, error) {
	raw := priv.Raw32()
	defer clear(raw[:])
	local, err := ecdh.X25519().NewPrivateKey(raw[:])
	if err != nil {
		return nil, errDM
	}
	pub, ok := parseNodePublicStrict(peer)
	if !ok {
		return nil, errDM
	}
	remote := pub.Raw32()
	public, err := ecdh.X25519().NewPublicKey(remote[:])
	if err != nil {
		return nil, errDM
	}
	return local.ECDH(public)
}

func (m Material) dmAEAD(self string, c DMContext, salt []byte) (cipher.AEAD, error) {
	if !c.Valid() || !dmID(self) || self == c.PeerDeviceID || m.ClientPrivate.IsZero() || m.ServerPrivate.IsZero() ||
		c.SelfMasterPublic != m.ClientPublic().String() || c.SelfServerPublic != m.ServerPublic().String() {
		return nil, errDM
	}
	return m.deviceAEAD(c.PeerMasterPublic, c.PeerServerPublic, salt, "mobe-tailcat/dm/v1/"+c.Purpose)
}

func (m Material) deviceAEAD(peerMaster, peerServer string, salt []byte, domain string) (cipher.AEAD, error) {
	master, err := dmSecret(m.ClientPrivate, peerMaster)
	if err != nil {
		return nil, errDM
	}
	defer clear(master)
	server, err := dmSecret(m.ServerPrivate, peerServer)
	if err != nil {
		return nil, errDM
	}
	defer clear(server)
	secret := append(master, server...)
	defer clear(secret)
	k, err := hkdf.Key(sha256.New, secret, salt, domain, 32)
	if err != nil {
		return nil, errDM
	}
	defer clear(k)
	block, err := aes.NewCipher(k)
	if err != nil {
		return nil, errDM
	}
	return cipher.NewGCMWithRandomNonce(block)
}

func (m Material) SealDM(self string, c DMContext, msg DMMessage) (string, error) {
	body, ok := dmDecode(msg.Payload, base64.RawURLEncoding.EncodedLen(maxDMBody))
	if !ok || !msg.Binding.valid(c.Purpose, body) || !msg.Binding.matches(self, c.PeerDeviceID, c.Purpose) {
		return "", errDM
	}
	salt := make([]byte, dmSaltSize)
	if _, err := rand.Read(salt); err != nil {
		return "", errDM
	}
	aead, err := m.dmAEAD(self, c, salt)
	if err != nil {
		return "", errDM
	}
	plaintext := append(msg.Binding.encode(), body...)
	defer clear(plaintext)
	sealed := aead.Seal(salt, nil, plaintext, c.aad(self, false))
	return base64.RawURLEncoding.EncodeToString(sealed), nil
}

func (m Material) OpenDM(self string, c DMContext, ciphertext string) (DMMessage, error) {
	raw, ok := dmDecode(ciphertext, maxDMBox)
	if !ok || len(raw) <= dmSaltSize {
		return DMMessage{}, errDM
	}
	aead, err := m.dmAEAD(self, c, raw[:dmSaltSize])
	if err != nil {
		return DMMessage{}, errDM
	}
	plain, err := aead.Open(nil, nil, raw[dmSaltSize:], c.aad(self, true))
	if err != nil {
		return DMMessage{}, errDM
	}
	defer clear(plain)
	b, body, ok := dmParse(plain)
	if !ok || !b.valid(c.Purpose, body) || !b.matches(c.PeerDeviceID, self, c.Purpose) {
		return DMMessage{}, errDM
	}
	return DMMessage{Binding: b, Payload: base64.RawURLEncoding.EncodeToString(body)}, nil
}
