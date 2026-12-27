// Package signedroster holds the pure rules of an organization's signed device
// list. It reads no file, clock or network. Package rosterexchange stores the list and
// passes it between devices.
//
// One device has one row. The row format is in contract/org-network/signed-roster.md
// and shared examples are in contract/fixtures/signed-roster/rows.json.
//
// The received bytes of a row are what is signed, stored and passed on. They are
// never encoded again. Decoding is stricter than encoding/json: field names match
// exactly, every field is present once, and text that JSON decoding would replace
// is refused, so the Go and Python sides accept the same rows.
//
// Signed is a row as it is stored and passed on. Fields is its decoded content, where
// a nil pointer is a JSON null. Only Verify makes a Row, so a Row is always verified;
// its trusted argument holds the signing public keys of the organization's managing
// devices in the spelling of the signer field. Decode does not check the signature. Row
// hands out fresh copies, so a caller cannot change a list through them.
package signedroster

import (
	"bytes"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"slices"
	"strings"
	"unicode/utf8"
)

const (
	purpose = "mobe-org-roster-row-v1\x00"
	version = 1

	MaxRow    = 64 << 10
	MaxText   = 1024
	MaxNumber = 1<<53 - 1

	StateActive        = "active"
	StateDeviceRemoved = "device-removed"
	StateMemberRemoved = "member-removed"
)

var stateRank = map[string]int{StateActive: 0, StateDeviceRemoved: 1, StateMemberRemoved: 2}

var (
	ErrInvalid   = errors.New("row is not valid")
	ErrOrg       = errors.New("row belongs to another organization")
	ErrSigner    = errors.New("signer is not trusted")
	ErrSignature = errors.New("signature does not match")
)

type Signed struct {
	Raw       []byte
	Signature []byte
}

type Fields struct {
	Org           string
	Device        string
	UID           *string
	DeviceUID     *string
	MasterPublic  *string
	ServerPublic  *string
	SigningPublic *string
	Spaces        []string
	State         string
	Join          uint64
	N             uint64
	Signer        string
}

type Row struct {
	fields Fields
	signed Signed
}

func (r Row) Fields() Fields {
	f, _ := Decode(r.signed.Raw)
	return f
}

func (r Row) Signed() Signed { return r.signed.clone() }

func (s Signed) clone() Signed {
	return Signed{Raw: bytes.Clone(s.Raw), Signature: bytes.Clone(s.Signature)}
}

func Verify(received Signed, trusted []string, org string) (Row, error) {
	f, err := Decode(received.Raw)
	if err != nil {
		return Row{}, err
	}
	if f.Org != org {
		return Row{}, ErrOrg
	}
	if !slices.Contains(trusted, f.Signer) {
		return Row{}, ErrSigner
	}
	key, _ := base64.StdEncoding.DecodeString(f.Signer)
	if !ed25519.Verify(key, slices.Concat([]byte(purpose), received.Raw), received.Signature) {
		return Row{}, ErrSignature
	}
	return Row{fields: f, signed: received.clone()}, nil
}

func Decode(raw []byte) (Fields, error) {
	var f Fields
	var v uint64
	err := object(raw, map[string]any{
		"v": &v, "org": &f.Org, "device": &f.Device, "uid": &f.UID, "deviceUid": &f.DeviceUID,
		"masterPublic": &f.MasterPublic, "serverPublic": &f.ServerPublic, "signingPublic": &f.SigningPublic,
		"spaces": &f.Spaces, "state": &f.State, "join": &f.Join, "n": &f.N, "signer": &f.Signer,
	})
	if err != nil || v != version || !f.valid() {
		return Fields{}, ErrInvalid
	}
	return f, nil
}

func (f Fields) valid() bool {
	if !text(f.Org) || !text(f.Device) || !number(f.Join) || !number(f.N) || !signingKey(f.Signer) {
		return false
	}
	if f.UID != nil && !text(*f.UID) {
		return false
	}
	if (f.DeviceUID == nil) != (f.SigningPublic == nil) ||
		f.DeviceUID != nil && (!lowerHex(*f.DeviceUID, 32) || !signingKey(*f.SigningPublic)) {
		return false
	}
	if (f.MasterPublic == nil) != (f.ServerPublic == nil) ||
		f.MasterPublic != nil && (!nodeKey(*f.MasterPublic) || !nodeKey(*f.ServerPublic) || *f.MasterPublic == *f.ServerPublic) {
		return false
	}
	if rank, known := stateRank[f.State]; !known || rank == 0 && f.MasterPublic == nil {
		return false
	}
	if f.Spaces == nil {
		return false
	}
	for i, space := range f.Spaces {
		if !text(space) || i > 0 && space <= f.Spaces[i-1] {
			return false
		}
	}
	return true
}

func object(raw []byte, fields map[string]any) error {
	if len(raw) > MaxRow {
		return ErrInvalid
	}
	d := json.NewDecoder(bytes.NewReader(raw))
	if start, err := d.Token(); err != nil || start != json.Delim('{') {
		return ErrInvalid
	}
	seen := map[string]bool{}
	for d.More() {
		token, err := d.Token()
		name, ok := token.(string)
		if err != nil || !ok || seen[name] || fields[name] == nil {
			return ErrInvalid
		}
		seen[name] = true
		if err := d.Decode(fields[name]); err != nil {
			return ErrInvalid
		}
	}
	if _, err := d.Token(); err != nil || len(seen) != len(fields) {
		return ErrInvalid
	}
	if _, err := d.Token(); err != io.EOF {
		return ErrInvalid
	}
	return nil
}

func text(s string) bool {
	return s != "" && len(s) <= MaxText && !strings.ContainsRune(s, utf8.RuneError)
}

func number(n uint64) bool { return n >= 1 && n <= MaxNumber }

func lowerHex(s string, size int) bool {
	return len(s) == size && strings.Trim(s, "0123456789abcdef") == ""
}

func nodeKey(s string) bool {
	digits, ok := strings.CutPrefix(s, "nodekey:")
	return ok && lowerHex(digits, 64) && strings.Trim(digits, "0") != ""
}

func ValidSigner(s string) bool { return signingKey(s) }

func signingKey(s string) bool {
	raw, err := base64.StdEncoding.DecodeString(s)
	return err == nil && len(raw) == ed25519.PublicKeySize && base64.StdEncoding.EncodeToString(raw) == s
}
