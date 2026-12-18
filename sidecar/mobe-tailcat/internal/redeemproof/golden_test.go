// Golden vector tests pinning redeemproof bearer and device-bound proofs against
// contract/tailcat-admission/redeem-proof.json. Verifies deterministic label
// derivation, canonical transcripts, expected MACs, negative cases, and no
// cross-purpose fallback.
package redeemproof

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"os"
	"strings"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
)

const goldenVectorPath = "../../../../contract/tailcat-admission/redeem-proof.json"

type goldenCorpus struct {
	SchemaVersion   int                    `json:"schemaVersion"`
	ProtocolVersion uint32                 `json:"protocolVersion"`
	Purpose         string                 `json:"purpose"`
	DevicePurpose   string                 `json:"devicePurpose"`
	Note            string                 `json:"note"`
	Fixtures        goldenFixtures         `json:"fixtures"`
	Positive        []goldenPositive       `json:"positive"`
	Negative        []goldenNegative       `json:"negative"`
	DevicePositive  []goldenDevicePositive `json:"devicePositive"`
	DeviceNegative  []goldenDeviceNegative `json:"deviceNegative"`
}

type goldenFixtures struct {
	KeyDerivation                     string `json:"keyDerivation"`
	PeerDerivation                    string `json:"peerDerivation"`
	ChallengeDerivation               string `json:"challengeDerivation"`
	AuthorityServerSeedLabel          string `json:"authorityServerSeedLabel"`
	AlternateAuthorityServerSeedLabel string `json:"alternateAuthorityServerSeedLabel"`
	RedeemerMasterSeedLabel           string `json:"redeemerMasterSeedLabel"`
	AlternateRedeemerMasterSeedLabel  string `json:"alternateRedeemerMasterSeedLabel"`
	ChallengeLabel                    string `json:"challengeLabel"`
	ReplayChallengeLabel              string `json:"replayChallengeLabel"`
	AuthorityServer                   string `json:"authorityServer"`
	AlternateAuthorityServer          string `json:"alternateAuthorityServer"`
	MasterPublic                      string `json:"masterPublic"`
	AlternateMasterPublic             string `json:"alternateMasterPublic"`
	Peer                              string `json:"peer"`
	AlternatePeer                     string `json:"alternatePeer"`
	ChallengeHex                      string `json:"challengeHex"`
	ReplayChallengeHex                string `json:"replayChallengeHex"`
}

type goldenContext struct {
	Peer            string `json:"peer"`
	AuthorityID     string `json:"authorityId"`
	AuthorityServer string `json:"authorityServer"`
	TailnetID       string `json:"tailnetId"`
	SpaceID         string `json:"spaceId"`
	InviteID        string `json:"inviteId"`
	Generation      string `json:"generation"`
	MasterPublic    string `json:"masterPublic"`
	OperationID     string `json:"operationId"`
	ChallengeHex    string `json:"challengeHex"`
}

type goldenPositive struct {
	Name              string        `json:"name"`
	ProverSeedLabel   string        `json:"proverSeedLabel"`
	VerifierSeedLabel string        `json:"verifierSeedLabel"`
	Context           goldenContext `json:"context"`
	TranscriptHex     string        `json:"transcriptHex"`
	ExpectedMacHex    string        `json:"expectedMacHex"`
}

type goldenDevicePositive struct {
	Name                  string        `json:"name"`
	ProverMasterSeedLabel string        `json:"proverMasterSeedLabel"`
	VerifierSeedLabel     string        `json:"verifierSeedLabel"`
	Context               goldenContext `json:"context"`
	TranscriptHex         string        `json:"transcriptHex"`
	ExpectedMacHex        string        `json:"expectedMacHex"`
}

type goldenOverride struct {
	Peer            *string `json:"peer"`
	AuthorityID     *string `json:"authorityId"`
	AuthorityServer *string `json:"authorityServer"`
	TailnetID       *string `json:"tailnetId"`
	SpaceID         *string `json:"spaceId"`
	InviteID        *string `json:"inviteId"`
	Generation      *string `json:"generation"`
	MasterPublic    *string `json:"masterPublic"`
	OperationID     *string `json:"operationId"`
	ChallengeHex    *string `json:"challengeHex"`
}

type goldenNegative struct {
	Name              string         `json:"name"`
	Base              string         `json:"base"`
	ProverSeedLabel   string         `json:"proverSeedLabel"`
	VerifierSeedLabel string         `json:"verifierSeedLabel"`
	Override          goldenOverride `json:"override"`
	MacHex            string         `json:"macHex"`
	ExpectVerify      *bool          `json:"expectVerify"`
	ExpectProveError  bool           `json:"expectProveError"`
}

type goldenDeviceNegative struct {
	Name                  string         `json:"name"`
	Base                  string         `json:"base"`
	ProverMasterSeedLabel string         `json:"proverMasterSeedLabel"`
	VerifierSeedLabel     string         `json:"verifierSeedLabel"`
	Override              goldenOverride `json:"override"`
	MacHex                string         `json:"macHex"`
	ExpectVerify          *bool          `json:"expectVerify"`
	ExpectProveError      bool           `json:"expectProveError"`
}

func decodeHex32(t *testing.T, s string) [32]byte {
	t.Helper()
	b, err := hex.DecodeString(s)
	if err != nil || len(b) != 32 {
		t.Fatalf("invalid 32-byte hex %q: err=%v len=%d", s, err, len(b))
	}
	var out [32]byte
	copy(out[:], b)
	return out
}

func (g goldenContext) toContext(t *testing.T) Context {
	t.Helper()
	return Context{
		Peer:            g.Peer,
		AuthorityID:     g.AuthorityID,
		AuthorityServer: g.AuthorityServer,
		TailnetID:       g.TailnetID,
		SpaceID:         g.SpaceID,
		InviteID:        g.InviteID,
		Generation:      g.Generation,
		MasterPublic:    g.MasterPublic,
		OperationID:     g.OperationID,
		Challenge:       decodeHex32(t, g.ChallengeHex),
	}
}

func applyOverride(base goldenContext, ov goldenOverride) goldenContext {
	out := base
	if ov.Peer != nil {
		out.Peer = *ov.Peer
	}
	if ov.AuthorityID != nil {
		out.AuthorityID = *ov.AuthorityID
	}
	if ov.AuthorityServer != nil {
		out.AuthorityServer = *ov.AuthorityServer
	}
	if ov.TailnetID != nil {
		out.TailnetID = *ov.TailnetID
	}
	if ov.SpaceID != nil {
		out.SpaceID = *ov.SpaceID
	}
	if ov.InviteID != nil {
		out.InviteID = *ov.InviteID
	}
	if ov.Generation != nil {
		out.Generation = *ov.Generation
	}
	if ov.MasterPublic != nil {
		out.MasterPublic = *ov.MasterPublic
	}
	if ov.OperationID != nil {
		out.OperationID = *ov.OperationID
	}
	if ov.ChallengeHex != nil {
		out.ChallengeHex = *ov.ChallengeHex
	}
	return out
}

func TestGoldenCorpus(t *testing.T) {
	raw, err := os.ReadFile(goldenVectorPath)
	if err != nil {
		t.Fatalf("read golden vector: %v", err)
	}
	var corpus goldenCorpus
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&corpus); err != nil {
		t.Fatalf("decode golden vector: %v", err)
	}
	if corpus.SchemaVersion != 1 || corpus.ProtocolVersion != ProtocolVersion ||
		corpus.Purpose != Purpose || corpus.DevicePurpose != DevicePurpose {
		t.Fatalf("corpus header mismatch: %+v", corpus)
	}
	if len(corpus.Positive) == 0 || len(corpus.Negative) == 0 ||
		len(corpus.DevicePositive) == 0 || len(corpus.DeviceNegative) == 0 {
		t.Fatal("corpus must contain positive and negative vectors for both bearer and device modes")
	}

	srv1 := syntheticNodePrivate(t, corpus.Fixtures.AuthorityServerSeedLabel)
	srv2 := syntheticNodePrivate(t, corpus.Fixtures.AlternateAuthorityServerSeedLabel)
	m1 := syntheticNodePrivate(t, corpus.Fixtures.RedeemerMasterSeedLabel)
	m2 := syntheticNodePrivate(t, corpus.Fixtures.AlternateRedeemerMasterSeedLabel)
	peer1, err := keys.DeriveClientPrivate(m1, srv1.Public())
	if err != nil {
		t.Fatalf("DeriveClientPrivate(m1): %v", err)
	}
	peer2, err := keys.DeriveClientPrivate(m2, srv1.Public())
	if err != nil {
		t.Fatalf("DeriveClientPrivate(m2): %v", err)
	}
	ch1 := syntheticChallenge(corpus.Fixtures.ChallengeLabel)
	ch2 := syntheticChallenge(corpus.Fixtures.ReplayChallengeLabel)

	if srv1.Public().String() != corpus.Fixtures.AuthorityServer ||
		srv2.Public().String() != corpus.Fixtures.AlternateAuthorityServer ||
		m1.Public().String() != corpus.Fixtures.MasterPublic ||
		m2.Public().String() != corpus.Fixtures.AlternateMasterPublic ||
		peer1.Public().String() != corpus.Fixtures.Peer ||
		peer2.Public().String() != corpus.Fixtures.AlternatePeer ||
		hex.EncodeToString(ch1[:]) != corpus.Fixtures.ChallengeHex ||
		hex.EncodeToString(ch2[:]) != corpus.Fixtures.ReplayChallengeHex {
		t.Fatal("derived synthetic fixtures do not match golden vector fixture fields")
	}

	positiveByName := make(map[string]goldenPositive, len(corpus.Positive))
	for _, tc := range corpus.Positive {
		positiveByName[tc.Name] = tc
		t.Run("positive/"+tc.Name, func(t *testing.T) {
			ctx := tc.Context.toContext(t)
			wantTranscript, err := hex.DecodeString(tc.TranscriptHex)
			if err != nil {
				t.Fatalf("decode transcriptHex: %v", err)
			}
			if got := encodeTranscript(ctx); !bytes.Equal(got, wantTranscript) {
				t.Fatalf("transcript mismatch:\n got: %x\nwant: %x", got, wantTranscript)
			}
			prover := syntheticNodePrivate(t, tc.ProverSeedLabel)
			verifier := syntheticNodePrivate(t, tc.VerifierSeedLabel)
			gotMac, err := Prove(prover, ctx)
			if err != nil {
				t.Fatalf("Prove failed: %v", err)
			}
			wantMac := decodeHex32(t, tc.ExpectedMacHex)
			if gotMac != wantMac {
				t.Fatalf("MAC mismatch:\n got: %x\nwant: %x", gotMac, wantMac)
			}
			if !Verify(verifier, ctx, wantMac) {
				t.Fatal("Verify rejected golden MAC")
			}
			deviceCtx := ctx
			deviceCtx.MasterPublic = ""
			if VerifyDevice(verifier, deviceCtx, wantMac) || VerifyDevice(verifier, ctx, wantMac) {
				t.Fatal("VerifyDevice accepted bearer golden MAC")
			}
		})
	}

	for _, tc := range corpus.Negative {
		t.Run("negative/"+tc.Name, func(t *testing.T) {
			base, ok := positiveByName[tc.Base]
			if !ok {
				t.Fatalf("unknown base vector %q", tc.Base)
			}
			ctx := applyOverride(base.Context, tc.Override).toContext(t)
			proverLabel := tc.ProverSeedLabel
			if proverLabel == "" {
				proverLabel = base.ProverSeedLabel
			}
			verifierLabel := tc.VerifierSeedLabel
			if verifierLabel == "" {
				verifierLabel = base.VerifierSeedLabel
			}
			macHex := tc.MacHex
			if macHex == "" {
				macHex = base.ExpectedMacHex
			}
			prover := syntheticNodePrivate(t, proverLabel)
			verifier := syntheticNodePrivate(t, verifierLabel)
			if tc.ExpectVerify != nil {
				if got := Verify(verifier, ctx, decodeHex32(t, macHex)); got != *tc.ExpectVerify {
					t.Fatalf("Verify = %v, want %v", got, *tc.ExpectVerify)
				}
			}
			_, proveErr := Prove(prover, ctx)
			if tc.ExpectProveError && proveErr == nil {
				t.Fatal("Prove succeeded, want error")
			}
			if !tc.ExpectProveError && proveErr != nil {
				t.Fatalf("Prove failed unexpectedly: %v", proveErr)
			}
		})
	}

	deviceByName := make(map[string]goldenDevicePositive, len(corpus.DevicePositive))
	for _, tc := range corpus.DevicePositive {
		deviceByName[tc.Name] = tc
		t.Run("devicePositive/"+tc.Name, func(t *testing.T) {
			ctx := tc.Context.toContext(t)
			wantTranscript, err := hex.DecodeString(tc.TranscriptHex)
			if err != nil {
				t.Fatalf("decode transcriptHex: %v", err)
			}
			if got := encodeDeviceTranscript(ctx); !bytes.Equal(got, wantTranscript) {
				t.Fatalf("device transcript mismatch:\n got: %x\nwant: %x", got, wantTranscript)
			}
			master := syntheticNodePrivate(t, tc.ProverMasterSeedLabel)
			verifier := syntheticNodePrivate(t, tc.VerifierSeedLabel)
			derived, err := keys.DeriveClientPrivate(master, verifier.Public())
			if err != nil {
				t.Fatalf("DeriveClientPrivate: %v", err)
			}
			gotMac, err := ProveDevice(derived, ctx)
			if err != nil {
				t.Fatalf("ProveDevice failed: %v", err)
			}
			wantMac := decodeHex32(t, tc.ExpectedMacHex)
			if gotMac != wantMac {
				t.Fatalf("device MAC mismatch:\n got: %x\nwant: %x", gotMac, wantMac)
			}
			if !VerifyDevice(verifier, ctx, wantMac) {
				t.Fatal("VerifyDevice rejected golden MAC")
			}
			bearerCtx := ctx
			bearerCtx.MasterPublic = master.Public().String()
			if Verify(verifier, bearerCtx, wantMac) || Verify(verifier, ctx, wantMac) {
				t.Fatal("Verify accepted device golden MAC")
			}
		})
	}

	for _, tc := range corpus.DeviceNegative {
		t.Run("deviceNegative/"+tc.Name, func(t *testing.T) {
			base, ok := deviceByName[tc.Base]
			if !ok {
				t.Fatalf("unknown device base vector %q", tc.Base)
			}
			ctx := applyOverride(base.Context, tc.Override).toContext(t)
			masterLabel := tc.ProverMasterSeedLabel
			if masterLabel == "" {
				masterLabel = base.ProverMasterSeedLabel
			}
			verifierLabel := tc.VerifierSeedLabel
			if verifierLabel == "" {
				verifierLabel = base.VerifierSeedLabel
			}
			macHex := tc.MacHex
			if macHex == "" {
				macHex = base.ExpectedMacHex
			}
			master := syntheticNodePrivate(t, masterLabel)
			baseServer := syntheticNodePrivate(t, base.VerifierSeedLabel)
			derived, err := keys.DeriveClientPrivate(master, baseServer.Public())
			if err != nil {
				t.Fatalf("DeriveClientPrivate: %v", err)
			}
			verifier := syntheticNodePrivate(t, verifierLabel)
			if tc.ExpectVerify != nil {
				if got := VerifyDevice(verifier, ctx, decodeHex32(t, macHex)); got != *tc.ExpectVerify {
					t.Fatalf("VerifyDevice = %v, want %v", got, *tc.ExpectVerify)
				}
			}
			_, proveErr := ProveDevice(derived, ctx)
			if tc.ExpectProveError && proveErr == nil {
				t.Fatal("ProveDevice succeeded, want error")
			}
			if !tc.ExpectProveError && proveErr != nil {
				t.Fatalf("ProveDevice failed unexpectedly: %v", proveErr)
			}
		})
	}
}
func TestInvitePreviewVectors(t *testing.T) {
	data, err := os.ReadFile("../../../../contract/sidecar-tailcat/invite-preview-v1.json")
	var vectors struct {
		Vectors []struct{ Op, Expected string }
	}
	if err != nil || json.Unmarshal(data, &vectors) != nil || len(vectors.Vectors) != 2 {
		t.Fatal("missing invite proof vectors")
	}
	var source goldenCorpus
	data, err = os.ReadFile(goldenVectorPath)
	if err != nil || json.Unmarshal(data, &source) != nil {
		t.Fatal("missing fixture")
	}
	master, server, ctx := syntheticFixture(t)
	c := Check{Peer: ctx.Peer, AuthorityID: ctx.AuthorityID, AuthorityServer: ctx.AuthorityServer, TailnetID: ctx.TailnetID, InviteID: ctx.InviteID, Digest: strings.Repeat("a", 64), RequestID: "request", Owner: "holder", DeviceID: "dev", MasterPublic: ctx.MasterPublic, ServerPublic: source.Fixtures.AlternateAuthorityServer, Challenge: ctx.Challenge}
	for _, v := range vectors.Vectors {
		if v.Op == "invite-confirm-v1" {
			c.OperationID = "consume"
			c.ProofDigest = strings.Repeat("b", 64)
		}
		mac, err := c.Prove(master)
		if err != nil || hex.EncodeToString(mac[:]) != v.Expected || !c.Verify(server, mac) {
			t.Fatalf("invalid vector %s", v.Op)
		}
		for _, change := range []func(*Check){func(x *Check) { x.Challenge[0] ^= 1 }, func(x *Check) { x.RequestID += "x" }, func(x *Check) { x.Owner += "x" }, func(x *Check) { x.DeviceID += "x" }, func(x *Check) { x.Digest = strings.Repeat("c", 64) }, func(x *Check) { x.OperationID = "other"; x.ProofDigest = strings.Repeat("d", 64) }} {
			copy := c
			change(&copy)
			if copy.Verify(server, mac) {
				t.Fatal("context substitution")
			}
		}
		if Verify(server, ctx, mac) {
			t.Fatal("cross-purpose proof")
		}
	}
}
