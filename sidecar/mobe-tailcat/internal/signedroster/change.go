// Declarations by which the old signing key confirms the new one. A chain is ordered
// from the oldest; each declaration starts with the key that the one before it ends with.
//
// VerifyChanges accepts or refuses a chain as a whole. It does not decide whether the
// chain concerns this device: the caller looks for the key it believes now. Shared
// examples are in contract/fixtures/signed-roster/signer-changes.json.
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
}

func VerifyChanges(chain []Signed, org string) ([]Change, error) {
	if len(chain) > MaxChanges {
		return nil, ErrInvalid
	}
	out := make([]Change, 0, len(chain))
	used := map[string]bool{}
	for i, received := range chain {
		c, err := verifyChange(received, org)
		if err != nil {
			return nil, err
		}
		if i == 0 {
			used[c.Previous] = true
		} else if c.Previous != out[i-1].Signer {
			return nil, ErrInvalid
		}
		if used[c.Signer] {
			return nil, ErrInvalid
		}
		used[c.Signer] = true
		out = append(out, c)
	}
	return out, nil
}

func verifyChange(received Signed, org string) (Change, error) {
	var c Change
	var v uint64
	var from string
	if len(received.Raw) > MaxChange || object(received.Raw, map[string]any{
		"v": &v, "org": &from, "previous": &c.Previous, "signer": &c.Signer,
	}) != nil || v != version || !text(from) || !signingKey(c.Previous) || !signingKey(c.Signer) {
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
