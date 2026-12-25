// Package connproof holds the pure functions by which a device proves to another
// that a connection key is its own. It reads no file, clock or network; package
// rosterexchange calls it. The byte layout is in contract/org-network/signed-roster.md
// and shared examples are in contract/fixtures/connection-proof/examples.json.
//
// Prove runs on the connecting device with its master private key. It derives the
// connection key for the accepting server key itself and answers only when the
// Exchange names that key, so a device answers only for itself. It answers for any
// Org, device and accepting key it is given, so the caller takes these from itself
// and from the current row it has checked, and only the Nonce from the other side.
// Verify runs on the accepting device with its server private key. The accepting
// device fills the Exchange from its own values: the connecting side from that
// device's row, its own side from itself and ConnectionPublic from the connection.
// Keys are nodekey: texts as in a row. The accepting device can compute the same
// answer, so an answer proves nothing to a third party.
//
// The caller owns the random number: it picks a fresh Nonce for one connection and
// accepts one answer for it. These functions keep no state and cannot tell that a
// Nonce was used before. The caller also decides whether the connecting row is one
// it admits, stores the proved key together with that row's join, which the proof
// does not cover, and deletes it when the row changes, as the contract says.
package connproof

import (
	"crypto/hmac"
	"encoding/binary"
	"errors"
	"strings"
	"unicode/utf8"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/redeemproof"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/signedroster"
	"tailscale.com/types/key"
)

const Purpose = "mobe-tailcat/connection-proof/v1"

var ErrInvalidInput = errors.New("invalid connection proof input")

type Exchange struct {
	Nonce [32]byte
	Org   string

	ConnectingDevice string
	ConnectingMaster string
	ConnectingServer string

	AcceptingDevice string
	AcceptingMaster string
	AcceptingServer string

	ConnectionPublic string
}

type publicKeys struct {
	connectingMaster key.NodePublic
	acceptingServer  key.NodePublic
	connection       key.NodePublic
}

func Prove(master key.NodePrivate, e Exchange) ([32]byte, error) {
	public, err := e.check()
	if err != nil || master.IsZero() || master.Public() != public.connectingMaster {
		return [32]byte{}, ErrInvalidInput
	}
	derived, err := keys.DeriveClientPrivate(master, public.acceptingServer)
	if err != nil || derived.Public() != public.connection {
		return [32]byte{}, ErrInvalidInput
	}
	return redeemproof.MAC(master, e.AcceptingServer, e.Nonce, Purpose, e.message())
}

func Verify(server key.NodePrivate, e Exchange, answer [32]byte) bool {
	public, err := e.check()
	if err != nil || server.IsZero() || server.Public() != public.acceptingServer {
		return false
	}
	expected, err := redeemproof.MAC(server, e.ConnectingMaster, e.Nonce, Purpose, e.message())
	return err == nil && hmac.Equal(expected[:], answer[:])
}

func (e Exchange) check() (publicKeys, error) {
	for _, s := range []string{e.Org, e.ConnectingDevice, e.AcceptingDevice} {
		if s == "" || len(s) > signedroster.MaxText || strings.ContainsRune(s, utf8.RuneError) {
			return publicKeys{}, ErrInvalidInput
		}
	}
	if e.ConnectingDevice == e.AcceptingDevice || e.Nonce == ([32]byte{}) {
		return publicKeys{}, ErrInvalidInput
	}
	var parsed [5]key.NodePublic
	used := map[key.NodePublic]bool{}
	for i, text := range []string{e.ConnectingMaster, e.ConnectingServer, e.AcceptingMaster, e.AcceptingServer, e.ConnectionPublic} {
		public, err := redeemproof.ParsePublic(text)
		if err != nil || used[public] {
			return publicKeys{}, ErrInvalidInput
		}
		parsed[i], used[public] = public, true
	}
	return publicKeys{connectingMaster: parsed[0], acceptingServer: parsed[3], connection: parsed[4]}, nil
}

func (e Exchange) message() []byte {
	var out []byte
	for _, field := range []string{
		Purpose, string(e.Nonce[:]), e.Org,
		e.ConnectingDevice, e.ConnectingMaster, e.ConnectingServer,
		e.AcceptingDevice, e.AcceptingMaster, e.AcceptingServer,
		e.ConnectionPublic,
	} {
		out = binary.BigEndian.AppendUint32(out, uint32(len(field)))
		out = append(out, field...)
	}
	return out
}
