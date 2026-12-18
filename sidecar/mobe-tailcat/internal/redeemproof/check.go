package redeemproof

import (
	"crypto/hmac"
	"encoding/binary"
	"tailscale.com/types/key"
)

type Check struct {
	Peer, AuthorityID, AuthorityServer, TailnetID, InviteID, Digest string
	RequestID, Owner, DeviceID, MasterPublic, ServerPublic          string
	OperationID, ProofDigest                                        string
	Challenge                                                       [32]byte
}

func (c Check) mac(secret key.NodePrivate, authority bool) ([32]byte, error) {
	priv, pub, err := parsePrivate(secret)
	if err != nil {
		return [32]byte{}, err
	}
	peer, _, e1 := parseCanonicalPublic(c.Peer)
	server, remote, e2 := parseCanonicalPublic(c.AuthorityServer)
	master, client, e3 := parseCanonicalPublic(c.MasterPublic)
	sender, _, e4 := parseCanonicalPublic(c.ServerPublic)
	if e1 != nil || e2 != nil || e3 != nil || e4 != nil || master == server || peer == server || master == peer || sender == master || sender == peer || sender == server || isAllZero(c.Challenge[:]) {
		return [32]byte{}, ErrInvalidInput
	}
	expected := master
	if authority {
		expected = server
		remote = client
	}
	if pub != expected {
		return [32]byte{}, ErrInvalidInput
	}
	purpose := "mobe-tailcat/invite-preview/v1"
	if c.OperationID != "" {
		if !validID(c.OperationID, 128) || len(c.ProofDigest) != 64 {
			return [32]byte{}, ErrInvalidInput
		}
		purpose = "mobe-tailcat/invite-confirm/v1"
	} else if c.ProofDigest != "" {
		return [32]byte{}, ErrInvalidInput
	}
	buf := appendLengthPrefixed(nil, []byte(purpose))
	buf = binary.BigEndian.AppendUint32(buf, ProtocolVersion)
	for _, v := range []string{c.RequestID, c.Peer, c.AuthorityID, c.AuthorityServer, c.TailnetID, c.InviteID, c.Digest, c.Owner, c.DeviceID, c.MasterPublic, c.ServerPublic} {
		if !validID(v, 1024) {
			return [32]byte{}, ErrInvalidInput
		}
		buf = appendLengthPrefixed(buf, []byte(v))
	}
	buf = appendLengthPrefixed(buf, c.Challenge[:])
	if c.OperationID != "" {
		buf = appendLengthPrefixed(buf, []byte(c.OperationID))
		buf = appendLengthPrefixed(buf, []byte(c.ProofDigest))
	}
	return computeMAC(priv, remote, c.Challenge, purpose, buf)
}

func (c Check) Prove(master key.NodePrivate) ([32]byte, error) { return c.mac(master, false) }

func (c Check) Verify(server key.NodePrivate, mac [32]byte) bool {
	expected, err := c.mac(server, true)
	return err == nil && hmac.Equal(expected[:], mac[:])
}
