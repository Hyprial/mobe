// Declarations of the managing device about signing keys. Without Device the old key
// confirms the next one; with it the key confirms that of another managing device.
//
// One list holds both: first the changes, oldest first, each starting with the key that
// the one before it ends with, then the confirmed devices, all signed with the last key.
// So a confirmed key confirms nobody: a declaration that it signs does not fit here.
//
// VerifyChanges accepts or refuses a list as a whole and Split divides it. Neither decides
// whether the list concerns this device: the caller looks for the key it believes now, and
// compares a confirmed key with the rows. Shared examples are in
// contract/fixtures/signed-roster/signer-changes.json.
package signedroster

import (
	"crypto/ed25519"
	"encoding/base64"
	"slices"
)

const (
	changePurpose = "mobe-org-roster-signer-v1\x00"

	MaxChange  = 4 << 10
	MaxChanges = 16
)

type Change struct {
	Previous string
	Signer   string
	Device   string
}

func Split(changes []Change) (chain, confirmed []Change) {
	at := slices.IndexFunc(changes, func(c Change) bool { return c.Device != "" })
	if at < 0 {
		return changes, nil
	}
	return changes[:at], changes[at:]
}

func VerifyChanges(received []Signed, org string) ([]Change, error) {
	if len(received) > MaxChanges {
		return nil, ErrInvalid
	}
	out := make([]Change, 0, len(received))
	keys, devices, current := map[string]bool{}, map[string]bool{}, ""
	for i, one := range received {
		c, err := verifyChange(one, org)
		if err != nil {
			return nil, err
		}
		if i == 0 {
			current = c.Previous
			keys[current] = true
		}
		if c.Previous != current || keys[c.Signer] || devices[c.Device] || c.Device == "" && len(devices) > 0 {
			return nil, ErrInvalid
		}
		keys[c.Signer] = true
		if c.Device == "" {
			current = c.Signer
		} else {
			devices[c.Device] = true
		}
		out = append(out, c)
	}
	return out, nil
}

func verifyChange(received Signed, org string) (Change, error) {
	var c Change
	var v uint64
	var from string
	fields := map[string]any{"v": &v, "org": &from, "previous": &c.Previous, "signer": &c.Signer}
	err := object(received.Raw, fields)
	if err != nil {
		v, from, c = 0, "", Change{}
		fields["device"] = &c.Device
		if err = object(received.Raw, fields); err == nil && !text(c.Device) {
			err = ErrInvalid
		}
	}
	if err != nil || len(received.Raw) > MaxChange || v != version || !text(from) || !signingKey(c.Previous) || !signingKey(c.Signer) {
		return Change{}, ErrInvalid
	}
	if from != org {
		return Change{}, ErrOrg
	}
	key, _ := base64.StdEncoding.DecodeString(c.Previous)
	if !ed25519.Verify(key, slices.Concat([]byte(changePurpose), received.Raw), received.Signature) {
		return Change{}, ErrSignature
	}
	return c, nil
}
