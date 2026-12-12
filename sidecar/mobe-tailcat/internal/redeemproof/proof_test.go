// Focused unit tests for redeemproof Prove and Verify: round-trip, every-field
// mutation, wrong keys, wrong challenge, low-order and non-canonical keys, key
// reuse, field bounds, transcript unambiguity, and non-leakage of secrets.
// Uses synthetic deterministic test-only inputs derived from explicit labels.
package redeemproof

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"strings"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"go4.org/mem"
	"tailscale.com/types/key"
)

func syntheticNodePrivate(t *testing.T, label string) key.NodePrivate {
	t.Helper()
	sum := sha256.Sum256([]byte(label))
	sum[0] &= 248
	sum[31] &= 127
	sum[31] |= 64
	return key.NodePrivateFromRaw32(mem.B(sum[:]))
}

func syntheticChallenge(label string) [32]byte {
	return sha256.Sum256([]byte(label))
}

func syntheticFixture(t *testing.T) (key.NodePrivate, key.NodePrivate, Context) {
	t.Helper()
	authorityServer := syntheticNodePrivate(t, "mobe-test-only/redeem-proof/v2/authority-server-key/1")
	redeemerMaster := syntheticNodePrivate(t, "mobe-test-only/redeem-proof/v2/redeemer-master-key/1")
	derived, err := keys.DeriveClientPrivate(redeemerMaster, authorityServer.Public())
	if err != nil {
		t.Fatalf("DeriveClientPrivate: %v", err)
	}
	ctx := Context{
		Peer:            derived.Public().String(),
		AuthorityID:     "dev-authority-synthetic-01",
		AuthorityServer: authorityServer.Public().String(),
		TailnetID:       "tn-root-synthetic-01",
		SpaceID:         "sp-sub-synthetic-01",
		InviteID:        "inv-synthetic-01",
		Generation:      "op-issue-synthetic-01",
		MasterPublic:    redeemerMaster.Public().String(),
		OperationID:     "op-redeem-synthetic-01",
		Challenge:       syntheticChallenge("mobe-test-only/redeem-proof/v2/challenge/conn-1"),
	}
	return redeemerMaster, authorityServer, ctx
}

func TestProveAndVerifyRoundTrip(t *testing.T) {
	master, server, ctx := syntheticFixture(t)
	mac, err := Prove(master, ctx)
	if err != nil {
		t.Fatalf("Prove failed: %v", err)
	}
	if mac == ([32]byte{}) {
		t.Fatal("Prove returned all-zero MAC")
	}
	if !Verify(server, ctx, mac) {
		t.Fatal("Verify rejected valid proof")
	}
	mac2, err := Prove(master, ctx)
	if err != nil {
		t.Fatalf("second Prove failed: %v", err)
	}
	if mac != mac2 {
		t.Fatal("Prove is not deterministic for identical inputs")
	}
	tampered := mac
	tampered[0] ^= 0x01
	if Verify(server, ctx, tampered) {
		t.Fatal("Verify accepted tampered MAC")
	}
	tamperedLast := mac
	tamperedLast[31] ^= 0x80
	if Verify(server, ctx, tamperedLast) {
		t.Fatal("Verify accepted MAC tampered in final byte")
	}
	if Verify(server, ctx, [32]byte{}) {
		t.Fatal("Verify accepted all-zero MAC")
	}
}

func TestEveryFieldMutationRejected(t *testing.T) {
	master, server, base := syntheticFixture(t)
	mac, err := Prove(master, base)
	if err != nil {
		t.Fatalf("Prove failed: %v", err)
	}
	otherMaster := syntheticNodePrivate(t, "mobe-test-only/redeem-proof/v2/redeemer-master-key/2")
	otherServer := syntheticNodePrivate(t, "mobe-test-only/redeem-proof/v2/authority-server-key/2")
	otherDerived, err := keys.DeriveClientPrivate(otherMaster, server.Public())
	if err != nil {
		t.Fatalf("DeriveClientPrivate: %v", err)
	}

	mutations := []struct {
		name   string
		mutate func(*Context)
	}{
		{"peer", func(c *Context) { c.Peer = otherDerived.Public().String() }},
		{"authorityId", func(c *Context) { c.AuthorityID = "dev-authority-synthetic-02" }},
		{"authorityServer", func(c *Context) { c.AuthorityServer = otherServer.Public().String() }},
		{"tailnetId", func(c *Context) { c.TailnetID = "tn-root-synthetic-02" }},
		{"spaceId", func(c *Context) { c.SpaceID = "sp-sub-synthetic-02" }},
		{"inviteId", func(c *Context) { c.InviteID = "inv-synthetic-02" }},
		{"generation", func(c *Context) { c.Generation = "op-issue-synthetic-02" }},
		{"masterPublic", func(c *Context) { c.MasterPublic = otherMaster.Public().String() }},
		{"operationId", func(c *Context) { c.OperationID = "op-redeem-synthetic-02" }},
		{"challenge", func(c *Context) { c.Challenge = syntheticChallenge("mobe-test-only/redeem-proof/v2/challenge/conn-2") }},
		{"challenge-single-bit", func(c *Context) { c.Challenge[15] ^= 0x04 }},
	}

	for _, tc := range mutations {
		t.Run(tc.name, func(t *testing.T) {
			mutated := base
			tc.mutate(&mutated)
			if Verify(server, mutated, mac) {
				t.Fatalf("Verify accepted mutation of %s", tc.name)
			}
		})
	}
}

func TestWrongKeysAndMismatchedKeysRejected(t *testing.T) {
	master, server, ctx := syntheticFixture(t)
	otherMaster := syntheticNodePrivate(t, "mobe-test-only/redeem-proof/v2/redeemer-master-key/2")
	otherServer := syntheticNodePrivate(t, "mobe-test-only/redeem-proof/v2/authority-server-key/2")

	mac, err := Prove(master, ctx)
	if err != nil {
		t.Fatalf("Prove failed: %v", err)
	}
	if !Verify(server, ctx, mac) {
		t.Fatal("Verify rejected baseline proof")
	}

	t.Run("verify with wrong server private key", func(t *testing.T) {
		if Verify(otherServer, ctx, mac) {
			t.Fatal("Verify accepted proof under wrong server key")
		}
	})

	t.Run("verify with wrong server key matching mutated AuthorityServer", func(t *testing.T) {
		otherCtx := ctx
		otherCtx.AuthorityServer = otherServer.Public().String()
		if Verify(otherServer, otherCtx, mac) {
			t.Fatal("Verify accepted proof replayed against another authority server")
		}
	})

	t.Run("prove with mismatched master private key", func(t *testing.T) {
		if _, err := Prove(otherMaster, ctx); !errors.Is(err, ErrInvalidInput) {
			t.Fatalf("Prove with mismatched master = %v, want ErrInvalidInput", err)
		}
	})

	t.Run("prove with zero master key", func(t *testing.T) {
		if _, err := Prove(key.NodePrivate{}, ctx); !errors.Is(err, ErrInvalidInput) {
			t.Fatalf("Prove with zero master = %v, want ErrInvalidInput", err)
		}
	})

	t.Run("verify with zero server key", func(t *testing.T) {
		if Verify(key.NodePrivate{}, ctx, mac) {
			t.Fatal("Verify accepted zero server private key")
		}
	})

	t.Run("role swap reflection rejected", func(t *testing.T) {
		swapped := ctx
		swapped.AuthorityServer = ctx.MasterPublic
		swapped.MasterPublic = ctx.AuthorityServer
		if Verify(master, swapped, mac) {
			t.Fatal("Verify accepted role-swapped reflection proof")
		}
	})
}

func TestInvalidKeysLowOrderAndReuseRejected(t *testing.T) {
	master, server, base := syntheticFixture(t)
	validMac, err := Prove(master, base)
	if err != nil {
		t.Fatalf("Prove failed: %v", err)
	}

	lowOrderHexes := []string{
		"0000000000000000000000000000000000000000000000000000000000000000",
		"0100000000000000000000000000000000000000000000000000000000000000",
		"e0eb7a7c3b41b8ae1656e3faf19fc46ada098deb9c32b1fd866205165f49b800",
		"5f9c95bca3508c24b1d0b1559c83ef5b04445cc4581c8e86d8224eddd09f1157",
		"ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
		"edffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
		"eeffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
		"0000000000000000000000000000000000000000000000000000000000000080",
		"0100000000000000000000000000000000000000000000000000000000000080",
		"e0eb7a7c3b41b8ae1656e3faf19fc46ada098deb9c32b1fd866205165f49b880",
		"5f9c95bca3508c24b1d0b1559c83ef5b04445cc4581c8e86d8224eddd09f11d7",
		"ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",
	}

	rawServer := server.Public().Raw32()
	rawServer[31] |= 0x80
	nonCanonicalHighBitServer := "nodekey:" + hex.EncodeToString(rawServer[:])

	rawMaster := master.Public().Raw32()
	rawMaster[31] |= 0x80
	nonCanonicalHighBitMaster := "nodekey:" + hex.EncodeToString(rawMaster[:])

	badKeyStrings := []string{
		"",
		"not-a-key",
		strings.TrimPrefix(base.AuthorityServer, "nodekey:"),
		strings.ToUpper(base.AuthorityServer),
		"nodekey:" + strings.ToUpper(strings.TrimPrefix(base.AuthorityServer, "nodekey:")),
		base.AuthorityServer + " ",
		" " + base.AuthorityServer,
		"privkey:" + strings.TrimPrefix(base.AuthorityServer, "nodekey:"),
		"nodekey:deadbeef",
		nonCanonicalHighBitServer,
		nonCanonicalHighBitMaster,
	}
	for _, h := range lowOrderHexes {
		badKeyStrings = append(badKeyStrings, "nodekey:"+h)
	}

	for _, bad := range badKeyStrings {
		cPeer := base
		cPeer.Peer = bad
		if _, err := Prove(master, cPeer); err == nil {
			t.Fatalf("Prove accepted bad Peer %q", bad)
		}
		if Verify(server, cPeer, validMac) {
			t.Fatalf("Verify accepted bad Peer %q", bad)
		}

		cServer := base
		cServer.AuthorityServer = bad
		if _, err := Prove(master, cServer); err == nil {
			t.Fatalf("Prove accepted bad AuthorityServer %q", bad)
		}
		if Verify(server, cServer, validMac) {
			t.Fatalf("Verify accepted bad AuthorityServer %q", bad)
		}

		cMaster := base
		cMaster.MasterPublic = bad
		if _, err := Prove(master, cMaster); err == nil {
			t.Fatalf("Prove accepted bad MasterPublic %q", bad)
		}
		if Verify(server, cMaster, validMac) {
			t.Fatalf("Verify accepted bad MasterPublic %q", bad)
		}
	}

	t.Run("reused peer equals master rejected", func(t *testing.T) {
		c := base
		c.Peer = c.MasterPublic
		if _, err := Prove(master, c); !errors.Is(err, ErrInvalidInput) {
			t.Fatalf("Prove with peer==master = %v, want ErrInvalidInput", err)
		}
		if Verify(server, c, validMac) {
			t.Fatal("Verify accepted peer==master")
		}
	})

	t.Run("reused peer equals authorityServer rejected", func(t *testing.T) {
		c := base
		c.Peer = c.AuthorityServer
		if _, err := Prove(master, c); !errors.Is(err, ErrInvalidInput) {
			t.Fatalf("Prove with peer==authorityServer = %v, want ErrInvalidInput", err)
		}
		if Verify(server, c, validMac) {
			t.Fatal("Verify accepted peer==authorityServer")
		}
	})

	t.Run("reused master equals authorityServer rejected", func(t *testing.T) {
		c := base
		c.MasterPublic = c.AuthorityServer
		if _, err := Prove(server, c); !errors.Is(err, ErrInvalidInput) {
			t.Fatalf("Prove with master==authorityServer = %v, want ErrInvalidInput", err)
		}
		if Verify(server, c, validMac) {
			t.Fatal("Verify accepted master==authorityServer")
		}
	})
}

func TestContextFieldValidationAndBounds(t *testing.T) {
	master, server, base := syntheticFixture(t)
	validMac, err := Prove(master, base)
	if err != nil {
		t.Fatalf("Prove failed: %v", err)
	}

	invalidCases := []struct {
		name   string
		mutate func(*Context)
	}{
		{"empty authorityId", func(c *Context) { c.AuthorityID = "" }},
		{"oversized authorityId", func(c *Context) { c.AuthorityID = strings.Repeat("a", 1025) }},
		{"invalid utf8 authorityId", func(c *Context) { c.AuthorityID = string([]byte{0xff, 0xfe}) }},
		{"empty tailnetId", func(c *Context) { c.TailnetID = "" }},
		{"oversized tailnetId", func(c *Context) { c.TailnetID = strings.Repeat("t", 1025) }},
		{"empty spaceId", func(c *Context) { c.SpaceID = "" }},
		{"oversized spaceId", func(c *Context) { c.SpaceID = strings.Repeat("s", 1025) }},
		{"empty inviteId", func(c *Context) { c.InviteID = "" }},
		{"oversized inviteId", func(c *Context) { c.InviteID = strings.Repeat("i", 129) }},
		{"empty generation", func(c *Context) { c.Generation = "" }},
		{"oversized generation", func(c *Context) { c.Generation = strings.Repeat("g", 129) }},
		{"empty operationId", func(c *Context) { c.OperationID = "" }},
		{"oversized operationId", func(c *Context) { c.OperationID = strings.Repeat("o", 129) }},
		{"zero challenge", func(c *Context) { c.Challenge = [32]byte{} }},
	}

	for _, tc := range invalidCases {
		t.Run(tc.name, func(t *testing.T) {
			c := base
			tc.mutate(&c)
			if _, err := Prove(master, c); !errors.Is(err, ErrInvalidInput) {
				t.Fatalf("Prove(%s) = %v, want ErrInvalidInput", tc.name, err)
			}
			if Verify(server, c, validMac) {
				t.Fatalf("Verify(%s) returned true, want false", tc.name)
			}
		})
	}
}

func TestLengthDelimitedTranscriptPreventsBoundaryAmbiguity(t *testing.T) {
	master, server, base := syntheticFixture(t)

	c1 := base
	c1.TailnetID = "ab"
	c1.SpaceID = "c"

	c2 := base
	c2.TailnetID = "a"
	c2.SpaceID = "bc"

	t1 := encodeTranscript(c1)
	t2 := encodeTranscript(c2)
	if bytes.Equal(t1, t2) {
		t.Fatal("length-delimited transcripts collided across adjacent field boundary")
	}

	mac1, err := Prove(master, c1)
	if err != nil {
		t.Fatalf("Prove c1: %v", err)
	}
	mac2, err := Prove(master, c2)
	if err != nil {
		t.Fatalf("Prove c2: %v", err)
	}
	if mac1 == mac2 {
		t.Fatal("MAC collided across adjacent field boundary")
	}
	if Verify(server, c2, mac1) {
		t.Fatal("Verify accepted cross-boundary shifted fields")
	}
}

func TestErrorsNeverLeakSecretMaterial(t *testing.T) {
	master, _, base := syntheticFixture(t)
	privText, err := master.MarshalText()
	if err != nil {
		t.Fatal(err)
	}
	rawHex := master.UntypedHexString()

	bad := base
	bad.AuthorityServer = "nodekey:0100000000000000000000000000000000000000000000000000000000000000"
	_, err = Prove(master, bad)
	if err == nil {
		t.Fatal("expected error")
	}
	msg := err.Error()
	for _, secret := range []string{string(privText), rawHex, "privkey:"} {
		if strings.Contains(msg, secret) {
			t.Fatalf("error leaked secret material: %q", msg)
		}
	}
}

func syntheticDeviceFixture(t *testing.T) (key.NodePrivate, key.NodePrivate, Context) {
	t.Helper()
	master, server, bearer := syntheticFixture(t)
	derived, err := keys.DeriveClientPrivate(master, server.Public())
	if err != nil {
		t.Fatalf("DeriveClientPrivate: %v", err)
	}
	ctx := bearer
	ctx.MasterPublic = ""
	return derived, server, ctx
}

func TestProveAndVerifyDeviceRoundTrip(t *testing.T) {
	derived, server, ctx := syntheticDeviceFixture(t)
	mac, err := ProveDevice(derived, ctx)
	if err != nil {
		t.Fatalf("ProveDevice failed: %v", err)
	}
	if mac == ([32]byte{}) {
		t.Fatal("ProveDevice returned all-zero MAC")
	}
	if !VerifyDevice(server, ctx, mac) {
		t.Fatal("VerifyDevice rejected valid device proof")
	}
	mac2, err := ProveDevice(derived, ctx)
	if err != nil || mac != mac2 {
		t.Fatalf("ProveDevice not deterministic: err=%v", err)
	}
	tampered := mac
	tampered[0] ^= 0x01
	if VerifyDevice(server, ctx, tampered) {
		t.Fatal("VerifyDevice accepted tampered MAC")
	}
	if VerifyDevice(server, ctx, [32]byte{}) {
		t.Fatal("VerifyDevice accepted all-zero MAC")
	}
}

func TestDeviceEveryFieldMismatchRejected(t *testing.T) {
	derived, server, base := syntheticDeviceFixture(t)
	mac, err := ProveDevice(derived, base)
	if err != nil {
		t.Fatalf("ProveDevice failed: %v", err)
	}
	otherMaster := syntheticNodePrivate(t, "mobe-test-only/redeem-proof/v2/redeemer-master-key/2")
	otherServer := syntheticNodePrivate(t, "mobe-test-only/redeem-proof/v2/authority-server-key/2")
	otherDerived, err := keys.DeriveClientPrivate(otherMaster, server.Public())
	if err != nil {
		t.Fatalf("DeriveClientPrivate: %v", err)
	}

	mutations := []struct {
		name   string
		mutate func(*Context)
	}{
		{"peer", func(c *Context) { c.Peer = otherDerived.Public().String() }},
		{"authorityId", func(c *Context) { c.AuthorityID = "dev-authority-synthetic-02" }},
		{"authorityServer", func(c *Context) { c.AuthorityServer = otherServer.Public().String() }},
		{"tailnetId", func(c *Context) { c.TailnetID = "tn-root-synthetic-02" }},
		{"spaceId", func(c *Context) { c.SpaceID = "sp-sub-synthetic-02" }},
		{"inviteId", func(c *Context) { c.InviteID = "inv-synthetic-02" }},
		{"generation", func(c *Context) { c.Generation = "op-issue-synthetic-02" }},
		{"operationId", func(c *Context) { c.OperationID = "op-redeem-synthetic-02" }},
		{"sessionReplayChallenge", func(c *Context) { c.Challenge = syntheticChallenge("mobe-test-only/redeem-proof/v2/challenge/conn-2") }},
		{"challengeSingleBit", func(c *Context) { c.Challenge[15] ^= 0x04 }},
	}

	for _, tc := range mutations {
		t.Run(tc.name, func(t *testing.T) {
			mutated := base
			tc.mutate(&mutated)
			if VerifyDevice(server, mutated, mac) {
				t.Fatalf("VerifyDevice accepted mutation of %s", tc.name)
			}
		})
	}
}

func TestDeviceWrongKeysValidationAndNoCrossPurposeFallback(t *testing.T) {
	master, server, bearerCtx := syntheticFixture(t)
	derived, _, deviceCtx := syntheticDeviceFixture(t)
	otherMaster := syntheticNodePrivate(t, "mobe-test-only/redeem-proof/v2/redeemer-master-key/2")
	otherServer := syntheticNodePrivate(t, "mobe-test-only/redeem-proof/v2/authority-server-key/2")
	otherDerived, err := keys.DeriveClientPrivate(otherMaster, server.Public())
	if err != nil {
		t.Fatalf("DeriveClientPrivate: %v", err)
	}

	bearerMac, err := Prove(master, bearerCtx)
	if err != nil {
		t.Fatalf("Prove bearer failed: %v", err)
	}
	deviceMac, err := ProveDevice(derived, deviceCtx)
	if err != nil {
		t.Fatalf("ProveDevice failed: %v", err)
	}

	t.Run("non-empty MasterPublic rejected by ProveDevice and VerifyDevice", func(t *testing.T) {
		if _, err := ProveDevice(derived, bearerCtx); !errors.Is(err, ErrInvalidInput) {
			t.Fatalf("ProveDevice with non-empty MasterPublic = %v, want ErrInvalidInput", err)
		}
		if VerifyDevice(server, bearerCtx, deviceMac) {
			t.Fatal("VerifyDevice accepted non-empty MasterPublic")
		}
	})

	t.Run("wrong derived or server private key rejected", func(t *testing.T) {
		if _, err := ProveDevice(otherDerived, deviceCtx); !errors.Is(err, ErrInvalidInput) {
			t.Fatalf("ProveDevice with wrong derived key = %v, want ErrInvalidInput", err)
		}
		if _, err := ProveDevice(master, deviceCtx); !errors.Is(err, ErrInvalidInput) {
			t.Fatalf("ProveDevice with master key = %v, want ErrInvalidInput", err)
		}
		if _, err := ProveDevice(key.NodePrivate{}, deviceCtx); !errors.Is(err, ErrInvalidInput) {
			t.Fatalf("ProveDevice with zero key = %v, want ErrInvalidInput", err)
		}
		if VerifyDevice(otherServer, deviceCtx, deviceMac) {
			t.Fatal("VerifyDevice accepted wrong server private key")
		}
		otherSrvCtx := deviceCtx
		otherSrvCtx.AuthorityServer = otherServer.Public().String()
		if VerifyDevice(otherServer, otherSrvCtx, deviceMac) {
			t.Fatal("VerifyDevice accepted proof under alternate server")
		}
		if VerifyDevice(key.NodePrivate{}, deviceCtx, deviceMac) {
			t.Fatal("VerifyDevice accepted zero server key")
		}
		swapped := deviceCtx
		swapped.Peer = deviceCtx.AuthorityServer
		swapped.AuthorityServer = deviceCtx.Peer
		if VerifyDevice(derived, swapped, deviceMac) {
			t.Fatal("VerifyDevice accepted role-swapped reflection proof")
		}
	})

	t.Run("peer equals authorityServer, low-order, zero challenge, empty fields rejected", func(t *testing.T) {
		reused := deviceCtx
		reused.Peer = reused.AuthorityServer
		if _, err := ProveDevice(server, reused); !errors.Is(err, ErrInvalidInput) {
			t.Fatalf("ProveDevice peer==authorityServer = %v, want ErrInvalidInput", err)
		}
		if VerifyDevice(server, reused, deviceMac) {
			t.Fatal("VerifyDevice accepted peer==authorityServer")
		}
		lowOrder := deviceCtx
		lowOrder.Peer = "nodekey:0100000000000000000000000000000000000000000000000000000000000000"
		if VerifyDevice(server, lowOrder, deviceMac) {
			t.Fatal("VerifyDevice accepted low-order peer")
		}
		zeroChallenge := deviceCtx
		zeroChallenge.Challenge = [32]byte{}
		if _, err := ProveDevice(derived, zeroChallenge); !errors.Is(err, ErrInvalidInput) {
			t.Fatalf("ProveDevice zero challenge = %v, want ErrInvalidInput", err)
		}
		if VerifyDevice(server, zeroChallenge, deviceMac) {
			t.Fatal("VerifyDevice accepted zero challenge")
		}
		emptyGen := deviceCtx
		emptyGen.Generation = ""
		if _, err := ProveDevice(derived, emptyGen); !errors.Is(err, ErrInvalidInput) {
			t.Fatalf("ProveDevice empty generation = %v, want ErrInvalidInput", err)
		}
		if VerifyDevice(server, emptyGen, deviceMac) {
			t.Fatal("VerifyDevice accepted empty generation")
		}
	})

	t.Run("no cross-purpose fallback between bearer and device proofs", func(t *testing.T) {
		if VerifyDevice(server, deviceCtx, bearerMac) {
			t.Fatal("VerifyDevice accepted bearer MAC")
		}
		if Verify(server, bearerCtx, deviceMac) {
			t.Fatal("Verify accepted device MAC")
		}
		if Verify(server, deviceCtx, deviceMac) {
			t.Fatal("Verify accepted device Context")
		}
		sameKeyBearer := bearerCtx
		sameKeyBearer.Peer = otherDerived.Public().String()
		sameKeyBearer.MasterPublic = derived.Public().String()
		sameKeyBearerMac, err := Prove(derived, sameKeyBearer)
		if err != nil {
			t.Fatalf("Prove with derived as master failed: %v", err)
		}
		if sameKeyBearerMac == deviceMac {
			t.Fatal("bearer and device MAC collided under same private key")
		}
		if VerifyDevice(server, deviceCtx, sameKeyBearerMac) {
			t.Fatal("VerifyDevice accepted bearer MAC derived from same key")
		}
		if Verify(server, sameKeyBearer, deviceMac) {
			t.Fatal("Verify accepted device MAC under same-key bearer context")
		}
	})

	t.Run("device transcript omits MasterPublic and prevents boundary ambiguity", func(t *testing.T) {
		c1 := deviceCtx
		c1.TailnetID = "ab"
		c1.SpaceID = "c"
		c2 := deviceCtx
		c2.TailnetID = "a"
		c2.SpaceID = "bc"
		if bytes.Equal(encodeDeviceTranscript(c1), encodeDeviceTranscript(c2)) {
			t.Fatal("device transcript collided across field boundary")
		}
		if bytes.Equal(encodeDeviceTranscript(deviceCtx), encodeTranscript(bearerCtx)) {
			t.Fatal("device and bearer transcripts collided")
		}
	})
}
