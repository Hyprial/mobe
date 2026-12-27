// Package membership owns durable tailnet membership. It never reads OrgFS.
//
// Signing keys: submitSigningKey calls exchange directly, because Execute would
// record a refusal as an error of the network and stop direct messages.
// Error.Remote marks a refusal the peer itself sent; only such a BAD_REQUEST means
// an authority without signing keys, since the request was checked here first.
// awaitRoster queues one load of the revision the authority named and waits up to
// five seconds for it. Readers that meet the same revision share it.
package membership

import (
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net"
	"slices"
	"sync"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/addressbook"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/controllog"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/rosterexchange"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/signingkeys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/outbound"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/redeemproof"
	"tailscale.com/types/key"
)

// ProtocolVersion is the sidecar stdio JSON-lines protocol version shared
// by local membership requests and package proto.
const ProtocolVersion = 8
const PeerVersion = 2
const MaxFrame = 1 << 20
const MaxNumber = 1<<53 - 1
const Lease = 300 * time.Second
const Timeout = 30 * time.Second

type Error struct {
	Value  string
	Detail *outbound.Detail
	Remote bool
}

func (e *Error) Error() string { return e.Value }
func fail(code string) error   { return &Error{Value: code} }
func ValidateDiagnostic(data json.RawMessage) bool {
	var detail outbound.Detail
	var fields map[string]json.RawMessage
	if json.Unmarshal(data, &fields) != nil || string(fields["bytesReceived"]) == "null" {
		return false
	}
	return DecodeFields(data, &detail) == nil && detail.Valid()
}
func Diagnostic(err error) (json.RawMessage, string) {
	var e *Error
	if errors.As(err, &e) && e.Detail != nil {
		data, _ := json.Marshal(e.Detail)
		return data, e.Detail.Message()
	}
	return nil, "Membership operation failed."
}
func Code(err error) string {
	var e *Error
	if errors.As(err, &e) {
		return e.Value
	}
	return "INTERNAL"
}

type AdmissionRead struct {
	AdmissionFetchParams
	Query *DMRosterQuery
}

type dmDevice struct {
	DeviceID     string `json:"deviceId"`
	Owner        string `json:"owner"`
	MasterPublic string `json:"masterPublic"`
	ServerPublic string `json:"serverPublic"`
}

type dmGrant struct {
	Decision       InviteDecision `json:"decision"`
	ExistingMember bool           `json:"existingMember"`
}

type DMRosterQuery struct {
	Authority       dmDevice  `json:"authority"`
	TailnetRevision uint64    `json:"tailnetRevision"`
	Grants          []dmGrant `json:"grants"`
}

type dmSeat struct {
	DeviceID   string `json:"deviceId"`
	UID        string `json:"uid"`
	AddedAt    string `json:"addedAt"`
	ACLAddedAt string `json:"aclAddedAt"`

	AccountVerified bool `json:"accountVerified,omitempty"`
}

type dmMember struct {
	DeviceID     string `json:"deviceId"`
	Owner        string `json:"owner"`
	MasterPublic string `json:"masterPublic"`
	ServerPublic string `json:"serverPublic"`
	UID          string `json:"uid"`
	AddedAt      string `json:"addedAt"`
	ACLAddedAt   string `json:"aclAddedAt"`
	Revision     string `json:"revision"`
	State        string `json:"state"`
}

type DMRoster struct {
	TailnetID         string     `json:"tailnetId"`
	SpaceID           string     `json:"spaceId"`
	AuthorityDeviceID string     `json:"authorityDeviceId"`
	TailnetRevision   uint64     `json:"tailnetRevision"`
	ScopeRevision     string     `json:"scopeRevision"`
	Revision          string     `json:"revision"`
	Members           []dmMember `json:"members"`

	SigningRevision string        `json:"signingRevision,omitempty"`
	SigningKeys     *[]SigningKey `json:"signingKeys,omitempty"`
}

type AdmissionFetchParams struct {
	TailnetID string `json:"tailnetId"`
	SpaceID   string `json:"spaceId"`
}

type AdmissionDescriptionProvider func(context.Context, AdmissionRead, Sender) (json.RawMessage, error)

type Sender struct {
	Owner        string `json:"owner"`
	DeviceID     string `json:"deviceId"`
	MasterPublic string `json:"masterPublic"`
	ServerPublic string `json:"serverPublic"`
	Address      string `json:"address"`
}
type Authority struct {
	Owner        string `json:"owner"`
	DeviceID     string `json:"deviceId"`
	MasterPublic string `json:"masterPublic"`
	ServerPublic string `json:"serverPublic"`
	Address      string `json:"address"`
	ControlPort  int    `json:"controlPort"`
}
type Member struct {
	Owner                string            `json:"owner"`
	DeviceID             string            `json:"deviceId"`
	MasterPublic         string            `json:"masterPublic"`
	ServerPublic         string            `json:"serverPublic"`
	ClientPublicByServer map[string]string `json:"clientPublicByServer"`
	Address              string            `json:"address"`
	State                string            `json:"state"`
	Revision             uint64            `json:"revision"`
}
type Migration struct {
	Source       string `json:"source"`
	SourceDigest string `json:"sourceDigest"`
	Completed    bool   `json:"completed"`
}
type Invite struct {
	InviteID          string `json:"inviteId"`
	Token             string `json:"token"`
	SpaceID           string `json:"spaceId,omitempty"`
	Owner             string `json:"owner,omitempty"`
	BoundOwner        string `json:"boundOwner,omitempty"`
	BoundSubject      string `json:"boundSubject,omitempty"`
	BoundClientPublic string `json:"boundClientPublic,omitempty"`
	ExpiresAtMs       int64  `json:"expiresAtMs"`
	State             string `json:"state"`
	DeviceID          string `json:"deviceId,omitempty"`
	Peer              string `json:"peer,omitempty"`
	MasterPublic      string `json:"masterPublic,omitempty"`
	ServerPublic      string `json:"serverPublic,omitempty"`
}

type InvitationRecord struct {
	Projection Projection    `json:"projectionV1,omitzero"`
	Confirmed  *Confirmation `json:"confirmedV1,omitempty"`
	Invite
	Generation     string `json:"generation"`
	ExistingMember bool   `json:"existingMember,omitempty"`
}

type InvitationRecords map[string]InvitationRecord

type InviteV3 struct {
	Version     int       `json:"version"`
	TailnetID   string    `json:"tailnetId"`
	Authority   Authority `json:"authority"`
	InviteID    string    `json:"inviteId"`
	Token       string    `json:"token"`
	ExpiresAtMs int64     `json:"expiresAtMs"`
}
type Tailnet = storedTailnet[InvitationRecord]

type storedTailnet[I any] struct {
	TailnetID          string            `json:"tailnetId"`
	Authority          Authority         `json:"authority"`
	AuthorityDeviceIDs []string          `json:"authorityDeviceIds,omitempty"`
	Revision           uint64            `json:"revision"`
	Members            map[string]Member `json:"members"`
	Migration          Migration         `json:"migration"`
	Invites            map[string]I      `json:"invites"`
	Closed             bool              `json:"closed,omitempty"`
	ClosedAtMs         int64             `json:"closedAtMs,omitempty"`
}
type Receipt struct {
	OperationID string          `json:"operationId"`
	Op          string          `json:"op"`
	TailnetID   string          `json:"tailnetId"`
	Request     json.RawMessage `json:"request"`
	Result      json.RawMessage `json:"result"`
}
type Store = membershipStore[InvitationRecord]

type membershipStore[I any] struct {
	SchemaVersion int                          `json:"schemaVersion"`
	Tailnets      map[string]*storedTailnet[I] `json:"tailnets"`
	Operations    map[string]Receipt           `json:"operations"`
}
type Request struct {
	V         int             `json:"v"`
	Op        string          `json:"op"`
	RequestID string          `json:"requestId"`
	Params    json.RawMessage `json:"params"`
	Sender    *Sender         `json:"sender,omitempty"`
}
type Response struct {
	V         int             `json:"v"`
	Event     string          `json:"event"`
	RequestID string          `json:"requestId"`
	Op        string          `json:"op"`
	Data      json.RawMessage `json:"data,omitempty"`
	Code      string          `json:"code,omitempty"`
	Message   string          `json:"message,omitempty"`
}
type InitParams struct {
	OperationID string    `json:"operationId"`
	TailnetID   string    `json:"tailnetId"`
	Authority   Authority `json:"authority"`
	Migration   Migration `json:"migration"`
	Members     []Member  `json:"members"`
}
type FetchParams struct {
	TailnetID string `json:"tailnetId"`
}
type AnnounceParams struct {
	OperationID          string            `json:"operationId"`
	TailnetID            string            `json:"tailnetId"`
	Address              string            `json:"address"`
	ClientPublicByServer map[string]string `json:"clientPublicByServer"`
}
type RevokeParams struct {
	OperationID      string   `json:"operationId"`
	TailnetID        string   `json:"tailnetId"`
	DeviceIDs        []string `json:"deviceIds"`
	ExpectedRevision uint64   `json:"expectedRevision"`
	Confirmed        bool     `json:"confirmed"`
	Reason           string   `json:"reason"`
}
type CreateParams struct {
	OperationID       string `json:"operationId"`
	TailnetID         string `json:"tailnetId"`
	SpaceID           string `json:"spaceId"`
	ExpiresAtMs       int64  `json:"expiresAtMs"`
	BoundOwner        string `json:"boundOwner,omitempty"`
	BoundSubject      string `json:"boundSubject,omitempty"`
	BoundClientPublic string `json:"boundClientPublic,omitempty"`
	ExistingMember    bool   `json:"existingMember,omitempty"`
}

const InviteStateIssued = "issued"
const InviteStateExpired = "expired"
const InviteStateRedeemed = "redeemed"
const InviteStateWithdrawn = "withdrawn"
const MaxDecisionsPage = 64

type DecisionsParams struct {
	TailnetID string `json:"tailnetId"`
	After     string `json:"after,omitempty"`
}

type WithdrawParams struct {
	OperationID string `json:"operationId"`
	TailnetID   string `json:"tailnetId"`
	InviteID    string `json:"inviteId"`
	Generation  string `json:"generation"`
}

type WithdrawResult struct {
	TailnetID    string `json:"tailnetId"`
	SpaceID      string `json:"spaceId"`
	InviteID     string `json:"inviteId"`
	Generation   string `json:"generation"`
	State        string `json:"state"`
	Withdrawn    bool   `json:"withdrawn"`
	Consumed     bool   `json:"consumed"`
	Owner        string `json:"owner"`
	DeviceID     string `json:"deviceId"`
	Peer         string `json:"peer"`
	MasterPublic string `json:"masterPublic"`
	ServerPublic string `json:"serverPublic"`
}

type InviteDecision struct {
	Revision     uint64        `json:"revision,omitempty"`
	Active       *bool         `json:"active,omitempty"`
	Confirmed    *Confirmation `json:"confirmedV1,omitempty"`
	BoundSubject string        `json:"boundSubject,omitempty"`
	InviteID     string        `json:"inviteId"`
	Generation   string        `json:"generation"`
	TailnetID    string        `json:"tailnetId"`
	SpaceID      string        `json:"spaceId"`
	State        string        `json:"state"`
	Owner        string        `json:"owner"`
	DeviceID     string        `json:"deviceId"`
	Peer         string        `json:"peer"`
	MasterPublic string        `json:"masterPublic"`
	ServerPublic string        `json:"serverPublic"`
}

type InviteDecisionsResult struct {
	Decisions []InviteDecision `json:"decisions"`
	Next      string           `json:"next"`
}

type RedeemParams struct {
	OperationID          string            `json:"operationId"`
	Invite               InviteV3          `json:"invite"`
	ClientPublicByServer map[string]string `json:"clientPublicByServer,omitempty"`
}
type RepinParams struct {
	OperationID      string    `json:"operationId"`
	TailnetID        string    `json:"tailnetId"`
	Authority        Authority `json:"authority"`
	ExpectedRevision uint64    `json:"expectedRevision"`
	Confirmed        bool      `json:"confirmed"`
}
type ShutdownParams struct {
	OperationID      string `json:"operationId"`
	TailnetID        string `json:"tailnetId"`
	ExpectedRevision uint64 `json:"expectedRevision"`
	Confirmed        bool   `json:"confirmed"`
	Reason           string `json:"reason"`
}
type ForgetParams struct {
	OperationID string `json:"operationId"`
	TailnetID   string `json:"tailnetId"`
	OrgDeleted  bool   `json:"orgDeleted,omitempty"`
	Left        bool   `json:"left,omitempty"`
}
type Roster struct {
	TailnetID    string    `json:"tailnetId"`
	Authority    Authority `json:"authority"`
	Revision     uint64    `json:"revision"`
	Members      []Member  `json:"members"`
	LeaseSeconds int       `json:"leaseSeconds"`
	DeviceID     string    `json:"deviceId,omitempty"`
	Closed       bool      `json:"closed,omitempty"`
	ClosedAtMs   int64     `json:"closedAtMs,omitempty"`
}
type RevokeResult struct {
	TailnetID   string   `json:"tailnetId"`
	Revision    uint64   `json:"revision"`
	DeviceIDs   []string `json:"deviceIds"`
	BackupPath  string   `json:"backupPath"`
	Propagation string   `json:"propagation"`
}
type Readiness struct {
	Sidecar bool `json:"sidecar"`
	Control bool `json:"control"`
	Member  bool `json:"member"`
}
type TailnetStatus struct {
	ReplicaPeer           *Member  `json:"replicaPeer,omitempty"`
	TailnetID             string   `json:"tailnetId"`
	Role                  string   `json:"role"`
	Revision              uint64   `json:"revision"`
	AuthorityDeviceID     string   `json:"authorityDeviceId"`
	AuthorityDeviceIDs    []string `json:"authorityDeviceIds,omitempty"`
	MemberReady           bool     `json:"memberReady"`
	LeaseRemainingSeconds *int     `json:"leaseRemainingSeconds"`
	ActiveCount           int      `json:"activeCount"`
	TombstoneCount        int      `json:"tombstoneCount"`
	Closed                bool     `json:"closed"`
	Code                  *string  `json:"code"`
	Members               []Member `json:"members"`
	rosterexchange.Standing
}
type Status struct {
	Readiness Readiness       `json:"readiness"`
	Tailnets  []TailnetStatus `json:"tailnets"`
}

type Dial func(context.Context, Authority) (net.Conn, error)
type Derive func(string) (string, error)

// Changed runs after releasing the membership mutex. The caller must close
// business streams that no longer pass admission before returning.
type Changed func(string, uint64, string)

type membershipFile[I any] struct {
	mu       sync.Mutex
	path     string
	unlock   func() error
	store    membershipStore[I]
	validate func(membershipStore[I]) error
	self     Sender
	closed   bool
	poisoned bool
	timers   map[string]*time.Timer
}

type DecisionStore struct {
	stampKey string
	enabled  map[string]uint64
	membershipFile[InvitationRecord]
}

type announceResult struct {
	TailnetID string `json:"tailnetId"`
	Revision  uint64 `json:"revision"`
	Member    Member `json:"member"`
}

type pendingRoster struct {
	pin      Authority
	revision uint64
}

type authorityGap struct {
	revision uint64
	desired  []string
	rows     map[string]Member
}

type Manager struct {
	requests     requestLog
	gaps         map[string]*authorityGap
	announced    map[string]map[string]uint64
	replicaLinks map[string]*replicaLink
	DecisionStore
	refreshMu            sync.Mutex
	pendingRosters       map[string]pendingRoster
	roster               *rosterexchange.Exchange
	addresses            *addressbook.Book
	rosterWake           chan struct{}
	retries              map[string]rosterRetry
	rosterApplied        chan struct{}
	derive               Derive
	dial                 Dial
	changed              Changed
	leases               map[string]time.Time
	codes                map[string]string
	expanded             map[string]AnnounceParams
	quiescent            func() bool
	admissionDescription AdmissionDescriptionProvider
	proofKeys            redemptionKeys
	suspended            map[string]bool
	signingKey           *signingkeys.Key
	keysPending          bool
	keySchedule          signingkeys.Schedule
	keyFile              *signingkeys.File
	keyFileErr           error
}

type redemptionKeys struct{ master, server key.NodePrivate }

func (m *Manager) SetRedemptionKeys(master, server key.NodePrivate) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.proofKeys = redemptionKeys{master, server}
}

func marshal(v any) json.RawMessage { b, _ := json.Marshal(v); return b }
func (m *Manager) SetHooks(changed Changed, quiescent func() bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.changed = changed
	m.quiescent = quiescent
}
func (m *Manager) SetAdmissionDescriptionProvider(provider AdmissionDescriptionProvider) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.admissionDescription = provider
}
func (m *membershipFile[I]) Close() {
	m.mu.Lock()
	defer m.mu.Unlock()
	if !m.closed {
		m.closed = true
		for _, timer := range m.timers {
			timer.Stop()
		}
		if m.unlock != nil {
			_ = m.unlock()
		}
	}
}

const dmRosterOp = "dm-roster"
const previewOp = "invite-preview-v1"
const confirmOp = "invite-confirm-v1"
const projectOp = "invite-project-v1"
const invalidateOp = "invite-invalidate-v1"

func checkOp(op string) bool    { return op == previewOp || op == confirmOp }
func exchangeOp(op string) bool { return op == "invite-redeem" || checkOp(op) }
func inviteRefused(err error) bool {
	var e *Error
	return errors.As(err, &e) && e.Remote && slices.Contains([]string{
		"MEMBER_CONFLICT", "OPERATION_CONFLICT", "INVITE_INVALID", "INVITE_EXPIRED",
		"INVITE_WITHDRAWN", "INVITE_CONSUMED", "INVITE_VERSION_UNSUPPORTED",
	}, e.Value)
}

type ProjectionParams struct {
	OperationID string `json:"operationId"`
	TailnetID   string `json:"tailnetId"`
	SpaceID     string `json:"spaceId"`
	InviteID    string `json:"inviteId"`
	Generation  string `json:"generation"`
	Expected    uint64 `json:"expectedRevision"`
	Name        string `json:"name,omitempty"`
	ACL         string `json:"aclSpaceId,omitempty"`
	Digest      string `json:"inviteDigest,omitempty"`
}

type ProjectionResult struct {
	TailnetID  string `json:"tailnetId"`
	SpaceID    string `json:"spaceId"`
	InviteID   string `json:"inviteId"`
	Generation string `json:"generation"`
	Revision   uint64 `json:"revision"`
	Active     bool   `json:"active"`
}

type Projection struct {
	Name     string `json:"name"`
	ACL      string `json:"aclSpaceId"`
	Digest   string `json:"inviteDigest"`
	Revision uint64 `json:"revision"`
	Active   bool   `json:"active"`
}

type Confirmation struct {
	Revision    uint64 `json:"revision"`
	Digest      string `json:"inviteDigest"`
	ACL         string `json:"aclSpaceId"`
	ExpiresAtMs int64  `json:"expiresAtMs"`
}

type CheckParams struct {
	OperationID          string            `json:"operationId,omitempty"`
	Invite               InviteV3          `json:"invite"`
	ClientPublicByServer map[string]string `json:"clientPublicByServer,omitempty"`
	Digest               string            `json:"inviteDigest"`
	Proof                string            `json:"proof,omitempty"`
}

func (p CheckParams) redeem() RedeemParams {
	return RedeemParams{p.OperationID, p.Invite, p.ClientPublicByServer}
}

type PreviewResult struct {
	Name        string `json:"name"`
	SpaceID     string `json:"spaceId"`
	ExpiresAtMs int64  `json:"expiresAtMs"`
	Proof       string `json:"proof"`
}

type challengeV1 struct {
	Nonce string `json:"nonce"`
}

func (p CheckParams) context(id, peer string, s Sender, nonce [32]byte) redeemproof.Check {
	a := p.Invite.Authority
	c := redeemproof.Check{RequestID: id, Peer: peer, AuthorityID: a.DeviceID, AuthorityServer: a.ServerPublic, TailnetID: p.Invite.TailnetID, InviteID: p.Invite.InviteID, Digest: p.Digest, Owner: s.Owner, DeviceID: s.DeviceID, MasterPublic: s.MasterPublic, ServerPublic: s.ServerPublic, Challenge: nonce, OperationID: p.OperationID}
	if p.OperationID != "" {
		sum := sha256.Sum256([]byte(p.Proof))
		c.ProofDigest = hex.EncodeToString(sum[:])
	}
	return c
}

func (m *Manager) answerCheck(conn net.Conn, r Request, pin Authority, self Sender, data json.RawMessage) error {
	var challenge challengeV1
	var p CheckParams
	if DecodeFields(data, &challenge) != nil || json.Unmarshal(r.Params, &p) != nil || p.Invite.Authority != pin {
		return fail("BAD_REQUEST")
	}
	nonce, ok := decodeProofBytes(challenge.Nonce)
	if !ok {
		return fail("BAD_REQUEST")
	}
	m.mu.Lock()
	master := m.proofKeys.master
	m.mu.Unlock()
	mac, err := p.context(r.RequestID, p.ClientPublicByServer[pin.ServerPublic], self, nonce).Prove(master)
	if err != nil {
		return fail("INVITE_INVALID")
	}
	if json.NewEncoder(conn).Encode(proofFrame{PeerVersion, "invite-proof", r.RequestID, base64.RawURLEncoding.EncodeToString(mac[:])}) != nil {
		return fail("AUTHORITY_UNREACHABLE")
	}
	return nil
}

func (m *DecisionStore) stamp(row InvitationRecord, p CheckParams, s Sender, peer string, nonce [32]byte) string {
	if m.stampKey == "" {
		m.stampKey = randomToken()
	}
	h := hmac.New(sha256.New, []byte(m.stampKey))
	h.Write(marshal([]any{row.Projection, row.Generation, row.SpaceID, row.ExpiresAtMs, p.Invite.TailnetID, p.Invite.InviteID, p.Invite.Authority, s.Owner, s.DeviceID, s.MasterPublic, s.ServerPublic, peer, nonce}))
	return base64.RawURLEncoding.EncodeToString(h.Sum(nonce[:]))
}

func (m *DecisionStore) checkLocked(p CheckParams, s Sender, peer string) (InvitationRecord, error) {
	row, err := m.admissionLocked(p.redeem(), s, peer)
	if err != nil || row.BoundOwner != "" || row.ExistingMember || row.State != InviteStateIssued {
		return InvitationRecord{}, fail("INVITE_INVALID")
	}
	if row.Projection.Revision != 0 && !row.Projection.Active {
		return InvitationRecord{}, fail("INVITE_INVALID")
	}
	if !row.Projection.Active || m.enabled[row.Generation] != row.Projection.Revision {
		return InvitationRecord{}, fail("SERVICE_UNAVAILABLE")
	}
	if row.Projection.Digest != p.Digest {
		return InvitationRecord{}, fail("INVITE_INVALID")
	}
	return row, nil
}

func (m *DecisionStore) checkInvite(conn net.Conn, r Request, peer string, server key.NodePrivate, derive Derive, deadline time.Time) (json.RawMessage, error) {
	var p CheckParams
	if json.Unmarshal(r.Params, &p) != nil || r.Sender == nil || server.IsZero() || server.Public().String() != p.Invite.Authority.ServerPublic {
		return nil, fail("INVITE_INVALID")
	}
	s := *r.Sender
	m.mu.Lock()
	issued, err := m.checkLocked(p, s, peer)
	m.mu.Unlock()
	if err != nil {
		return nil, err
	}
	var nonce [32]byte
	if _, err := rand.Read(nonce[:]); err != nil {
		return nil, fail("INTERNAL")
	}
	if json.NewEncoder(conn).Encode(Response{V: PeerVersion, Event: "invite-challenge", RequestID: r.RequestID, Op: r.Op, Data: marshal(challengeV1{base64.RawURLEncoding.EncodeToString(nonce[:])})}) != nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	frame, _, err := readControlFrame(conn)
	if err != nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	var proof proofFrame
	if DecodeFields(frame, &proof) != nil || proof.Op != "invite-proof" || proof.RequestID != r.RequestID || proof.V != PeerVersion {
		return nil, fail("INVITE_INVALID")
	}
	mac, ok := decodeProofBytes(proof.MAC)
	m.mu.Lock()
	defer m.mu.Unlock()
	row, err := m.checkLocked(p, s, peer)
	if err != nil || !time.Now().Before(deadline) || row.Generation != issued.Generation || row.Projection != issued.Projection || !ok || !p.context(r.RequestID, peer, s, nonce).Verify(server, mac) {
		return nil, fail("INVITE_INVALID")
	}
	tn := m.store.Tailnets[p.Invite.TailnetID]
	if r.Op == previewOp {
		if checkInviteAdmitPreconditions(m.store, tn, row, s, peer, m.self.ServerPublic, p.ClientPublicByServer, derive != nil) != nil || inviteClaimsConflict(tn, row, s) {
			return nil, fail("INVITE_INVALID")
		}
		return bounded(PreviewResult{row.Projection.Name, row.SpaceID, row.ExpiresAtMs, m.stamp(row, p, s, peer, nonce)})
	}
	raw, err := base64.RawURLEncoding.DecodeString(p.Proof)
	if err != nil || len(raw) != 64 || !hmac.Equal([]byte(p.Proof), []byte(m.stamp(row, p, s, peer, [32]byte(raw[:32])))) {
		return nil, fail("INVITE_INVALID")
	}
	row.Confirmed = &Confirmation{row.Projection.Revision, p.Digest, row.Projection.ACL, row.ExpiresAtMs}
	return m.consumeLocked(row, p.redeem(), s, peer, derive)
}

const (
	signingKeySetOp    = "signing-key-set"
	memberSigningKeyOp = "member-signing-key"
	signingKeyBudget   = 10 * time.Second
)

type DMRosterParams struct {
	TailnetID   string `json:"tailnetId"`
	SpaceID     string `json:"spaceId"`
	SigningKeys bool   `json:"signingKeys,omitempty"`
}

type SigningKeyParams struct {
	TailnetID string `json:"tailnetId"`
	DeviceUID string `json:"deviceUid"`
	PublicKey string `json:"publicKey"`
}

func (p SigningKeyParams) key() signingkeys.Key {
	return signingkeys.Key{DeviceUID: p.DeviceUID, PublicKey: p.PublicKey}
}

type SigningKey struct {
	DeviceID  string `json:"deviceId"`
	DeviceUID string `json:"deviceUid"`
	PublicKey string `json:"publicKey"`
}

func (k SigningKey) key() signingkeys.Key {
	return signingkeys.Key{DeviceUID: k.DeviceUID, PublicKey: k.PublicKey}
}

func (m *Manager) SigningKeyFileError() error { return m.keyFileErr }

func (m *Manager) setSigningKey(r Request) (json.RawMessage, error) {
	var key signingkeys.Key
	_ = json.Unmarshal(r.Params, &key)
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.closed || m.poisoned {
		return nil, fail("MEMBERSHIP_STORE_INVALID")
	}
	if m.signingKey == nil || *m.signingKey != key {
		m.signingKey, m.keysPending = &key, true
	}
	return bounded(key)
}

func (m *Manager) keyMemberLocked(tailnetID, deviceID string) (signingkeys.Member, bool) {
	tn := m.store.Tailnets[tailnetID]
	if tn == nil || tn.Closed || tn.Members[deviceID].State != "active" {
		return signingkeys.Member{}, false
	}
	row := tn.Members[deviceID]
	return signingkeys.Member{Owner: row.Owner, MasterPublic: row.MasterPublic, ServerPublic: row.ServerPublic}, true
}

func (m *Manager) putSigningKeyLocked(tailnetID, deviceID string, key signingkeys.Key) error {
	switch m.keyFile.Put(tailnetID, deviceID, key, m.keyMemberLocked) {
	case nil:
		return nil
	case signingkeys.ErrConflict:
		return fail("MEMBER_CONFLICT")
	}
	return fail("MEMBERSHIP_STORE_INVALID")
}

func (m *Manager) acceptSigningKey(r Request, peer string) (json.RawMessage, error) {
	var p SigningKeyParams
	_ = json.Unmarshal(r.Params, &p)
	m.mu.Lock()
	defer m.mu.Unlock()
	if _, err := m.localLocked(r, *r.Sender, peer, true); err != nil {
		return nil, err
	}
	if err := m.putSigningKeyLocked(p.TailnetID, r.Sender.DeviceID, p.key()); err != nil {
		return nil, err
	}
	return bounded(SigningKey{r.Sender.DeviceID, p.DeviceUID, p.PublicKey})
}

func signingRevision(tailnetID, spaceID string, keys []SigningKey) string {
	digest := sha256.Sum256(marshal([]any{tailnetID, spaceID, keys}))
	return hex.EncodeToString(digest[:])
}

func (m *Manager) addSigningKeysLocked(out *DMRoster) {
	keys := []SigningKey{}
	for _, row := range out.Members {
		if key, ok := m.keyFile.Get(out.TailnetID, row.DeviceID, m.keyMemberLocked); ok {
			keys = append(keys, SigningKey{row.DeviceID, key.DeviceUID, key.PublicKey})
		}
	}
	out.SigningKeys, out.SigningRevision = &keys, signingRevision(out.TailnetID, out.SpaceID, keys)
	m.noteOwnKeyLocked(*out, m.keySchedule.Current(out.TailnetID))
}

func (m *Manager) noteOwnKeyLocked(out DMRoster, network *signingkeys.Network) {
	if out.SigningKeys == nil || m.signingKey == nil {
		return
	}
	want := SigningKey{m.self.DeviceID, m.signingKey.DeviceUID, m.signingKey.PublicKey}
	if !slices.Contains(*out.SigningKeys, want) && m.keySchedule.Missing(out.TailnetID, network, out.AuthorityDeviceID, *m.signingKey) {
		m.keysPending = true
	}
}

func (m *Manager) keyedReadError(p DMRosterParams, pin Authority, network *signingkeys.Network, err error) error {
	var e *Error
	if !p.SigningKeys || !errors.As(err, &e) || !e.Remote || e.Value != "BAD_REQUEST" {
		return err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if tn := m.store.Tailnets[p.TailnetID]; tn != nil && tn.Authority == pin {
		m.keySchedule.RefusesKeys(p.TailnetID, network, pin.DeviceID)
	}
	return fail("PEER_UPGRADE_REQUIRED")
}

type rosterBehind struct {
	error
	tailnetID string
	hint      pendingRoster
}

func (e *rosterBehind) Unwrap() error { return e.error }

func (m *Manager) awaitRoster(ctx context.Context, behind *rosterBehind) bool {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	for queued := false; ; queued = true {
		m.mu.Lock()
		tn, applied := m.store.Tailnets[behind.tailnetID], m.rosterApplied
		current := tn != nil && !tn.Closed && tn.Authority == behind.hint.pin
		loaded := current && tn.Revision >= behind.hint.revision
		if current && !loaded && !queued {
			m.queueRosterLocked(behind.tailnetID, behind.hint)
		}
		m.mu.Unlock()
		if !current || loaded {
			return loaded
		}
		select {
		case <-applied:
		case <-ctx.Done():
			return false
		}
	}
}

func (m *Manager) takeKeysPending() bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	pending := m.keysPending
	m.keysPending = false
	return pending
}

func (m *Manager) submitPendingKeys(ctx context.Context) {
	m.refreshMu.Lock()
	defer m.refreshMu.Unlock()
	m.mu.Lock()
	ids := []string{}
	for id := range m.store.Tailnets {
		ids = append(ids, id)
	}
	m.mu.Unlock()
	var workers sync.WaitGroup
	defer workers.Wait()
	for _, id := range ids {
		workers.Add(1)
		go func() { defer workers.Done(); m.submitSigningKey(ctx, id, false) }()
	}
}

func (m *Manager) submitSigningKey(ctx context.Context, id string, refreshed bool) {
	m.mu.Lock()
	tn := m.store.Tailnets[id]
	if tn == nil || tn.Closed || !m.valid(tn, time.Now()) {
		m.mu.Unlock()
		return
	}
	if refreshed {
		m.keySchedule.Refreshed(id)
	}
	if m.signingKey == nil {
		m.mu.Unlock()
		return
	}
	key, self, network := *m.signingKey, m.self, m.keySchedule.Current(id)
	due := []Authority{}
	for _, pin := range tn.pins() {
		if !m.keySchedule.Due(id, pin.DeviceID, key) {
			continue
		}
		if isAuthority(pin, self) {
			outcome := keyOutcome(m.putSigningKeyLocked(id, self.DeviceID, key))
			m.keySchedule.Done(id, network, pin.DeviceID, key, outcome)
			continue
		}
		due = append(due, pin)
	}
	m.mu.Unlock()

	currentLocked := func(pin Authority) bool {
		tn := m.store.Tailnets[id]
		if tn == nil || tn.Closed || !m.keySchedule.IsCurrent(id, network) || !m.valid(tn, time.Now()) ||
			m.self != self || m.signingKey == nil || *m.signingKey != key || !slices.Contains(tn.authorityIDs(), pin.DeviceID) {
			return false
		}
		row := tn.Members[pin.DeviceID]
		if row.State != "active" {
			return false
		}
		if pin.DeviceID == tn.Authority.DeviceID {
			return tn.Authority == pin
		}
		return pin == (Authority{row.Owner, row.DeviceID, row.MasterPublic, row.ServerPublic, row.Address, tn.Authority.ControlPort})
	}
	deadline := time.Now().Add(signingKeyBudget)
	want := SigningKey{self.DeviceID, key.DeviceUID, key.PublicKey}
	for i, pin := range due {
		stopped := false
		current := func() bool {
			m.mu.Lock()
			defer m.mu.Unlock()
			stopped = !currentLocked(pin)
			return !stopped
		}
		attempt, stop := context.WithTimeout(ctx, time.Until(deadline)/time.Duration(len(due)-i))
		data, err := m.exchangeVersion(attempt, pin, Request{Op: memberSigningKeyOp, RequestID: randomToken(),
			Params: marshal(SigningKeyParams{id, key.DeviceUID, key.PublicKey})}, self, PeerVersion, current)
		stop()
		if ctx.Err() != nil {
			return
		}
		var stored SigningKey
		if err == nil && (json.Unmarshal(data, &stored) != nil || stored != want) {
			err = fail("BAD_REQUEST")
		}
		m.mu.Lock()
		if !stopped && currentLocked(pin) {
			m.keySchedule.Done(id, network, pin.DeviceID, key, keyOutcome(err))
		}
		m.mu.Unlock()
	}
}

func keyOutcome(err error) signingkeys.Outcome {
	var e *Error
	switch {
	case err == nil:
		return signingkeys.Accepted
	case errors.As(err, &e) && !e.Remote && (e.Value == "AUTHORITY_UNREACHABLE" || e.Value == "MEMBERSHIP_STORE_INVALID"):
		return signingkeys.Unreached
	}
	return signingkeys.Refused
}

func (m *Manager) Expire() {
	m.mu.Lock()
	if m.closed {
		m.mu.Unlock()
		return
	}
	changes := map[string]uint64{}
	for id, link := range m.replicaLinks {
		if !time.Now().Before(link.until) {
			delete(m.replicaLinks, id)
			if tn := m.store.Tailnets[id]; tn != nil {
				changes[id] = tn.Revision
			}
		}
	}
	for id, end := range m.leases {
		if !time.Now().Before(end) {
			delete(m.leases, id)
			m.codes[id] = "MEMBERSHIP_LEASE_EXPIRED"
			if tn := m.store.Tailnets[id]; tn != nil {
				changes[id] = tn.Revision
			}
		}
	}
	hook := m.changed
	m.mu.Unlock()
	if hook != nil {
		for id, rev := range changes {
			hook(id, rev, "MEMBERSHIP_LEASE_EXPIRED")
		}
	}
}

type requestLog struct {
	logf    func(string, ...any)
	noted   map[string]bool
	control *controllog.Log
}

func askDone(trace *controllog.Asking, failure *error) {
	code := ""
	if *failure != nil {
		if code = Code(*failure); code == "" || code == "OK" {
			code = "OTHER"
		}
	}
	trace.Done(code)
}
