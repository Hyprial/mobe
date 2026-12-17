// Package membership owns durable tailnet membership. It never reads OrgFS.
package membership

import (
	"context"
	"encoding/json"
	"errors"
	"net"
	"sync"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/outbound"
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

const admissionFetchOp = "org-admission-fetch"
const dmRosterOp = "dm-roster"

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
}

type dmSeats struct {
	ScopeRevision string   `json:"scopeRevision"`
	Seats         []dmSeat `json:"seats"`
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
}

type AdmissionFetchParams struct {
	TailnetID string `json:"tailnetId"`
	SpaceID   string `json:"spaceId"`
}

type AdmissionFetchResult struct {
	TailnetID         string          `json:"tailnetId"`
	SpaceID           string          `json:"spaceId"`
	AuthorityDeviceID string          `json:"authorityDeviceId"`
	Description       json.RawMessage `json:"description"`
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
	BoundSubject string `json:"boundSubject,omitempty"`
	InviteID     string `json:"inviteId"`
	Generation   string `json:"generation"`
	TailnetID    string `json:"tailnetId"`
	SpaceID      string `json:"spaceId"`
	State        string `json:"state"`
	Owner        string `json:"owner"`
	DeviceID     string `json:"deviceId"`
	Peer         string `json:"peer"`
	MasterPublic string `json:"masterPublic"`
	ServerPublic string `json:"serverPublic"`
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
	gaps         map[string]*authorityGap
	announced    map[string]map[string]uint64
	replicaLinks map[string]*replicaLink
	DecisionStore
	refreshMu            sync.Mutex
	pendingRosters       map[string]pendingRoster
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
