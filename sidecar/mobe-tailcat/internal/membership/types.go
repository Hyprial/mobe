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
const ProtocolVersion = 7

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

type LeaveNoticeParams struct {
	TailnetID string `json:"tailnetId"`
	SpaceID   string `json:"spaceId"`
}

const localDetachOp = "tailnet-detach-local"

type localDetachRequest struct {
	TailnetID   string `json:"tailnetId"`
	OperationID string `json:"operationId"`
}

type localDetachIntent struct {
	TailnetID            string `json:"tailnetId"`
	OperationID          string `json:"operationId"`
	Owner                string `json:"owner"`
	DeviceID             string `json:"deviceId"`
	AuthorityDeviceID    string `json:"authorityDeviceId"`
	AuthorityFingerprint string `json:"authorityFingerprint"`
	Consumed             bool   `json:"consumed,omitempty"`
}

const admissionFetchOp = "org-admission-fetch"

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

type AdmissionDescriptionProvider func(context.Context, AdmissionFetchParams, Sender) (json.RawMessage, error)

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
type OrgBinding struct {
	Org      string `json:"org"`
	InviteID string `json:"inviteId"`
}

type OrgInviteSubject struct {
	Issuer string `json:"issuer"`
	UID    string `json:"uid"`
}

type OrgInviteCallback struct {
	Phase           string     `json:"phase"`
	TailnetID       string     `json:"tailnetId"`
	TailnetInviteID string     `json:"tailnetInviteId"`
	OrgBinding      OrgBinding `json:"orgBinding"`
	Authority       Authority  `json:"authority"`
	Sender          Sender     `json:"sender"`
	Peer            string     `json:"peer"`
	IDToken         string     `json:"idToken,omitempty"`
	Issuer          string     `json:"issuer,omitempty"`
	UID             string     `json:"uid,omitempty"`
}

type OrgInviteCallbackResult struct {
	Subject   OrgInviteSubject
	Committed bool
}

type OrgInviteProvider func(context.Context, OrgInviteCallback) (OrgInviteCallbackResult, error)

type Invite struct {
	InviteID    string            `json:"inviteId"`
	Token       string            `json:"token"`
	Owner       string            `json:"owner"`
	ExpiresAtMs int64             `json:"expiresAtMs"`
	State       string            `json:"state"`
	DeviceID    string            `json:"deviceId"`
	OrgBinding  *OrgBinding       `json:"orgBinding,omitempty"`
	Authority   *Authority        `json:"authority,omitempty"`
	Subject     *OrgInviteSubject `json:"subject,omitempty"`
}
type InviteV2 struct {
	Version                 int         `json:"version"`
	TailnetID               string      `json:"tailnetId"`
	Authority               Authority   `json:"authority"`
	InviteID                string      `json:"inviteId"`
	Token                   string      `json:"token"`
	Owner                   string      `json:"owner"`
	ExpiresAtMs             int64       `json:"expiresAtMs"`
	OrgBinding              *OrgBinding `json:"orgBinding,omitempty"`
	AuthorityKeyFingerprint string      `json:"authorityKeyFingerprint,omitempty"`
}
type Tailnet struct {
	TailnetID  string            `json:"tailnetId"`
	Authority  Authority         `json:"authority"`
	Revision   uint64            `json:"revision"`
	Members    map[string]Member `json:"members"`
	Migration  Migration         `json:"migration"`
	Invites    map[string]Invite `json:"invites"`
	Closed     bool              `json:"closed,omitempty"`
	ClosedAtMs int64             `json:"closedAtMs,omitempty"`
}
type Receipt struct {
	OperationID string          `json:"operationId"`
	Op          string          `json:"op"`
	TailnetID   string          `json:"tailnetId"`
	Request     json.RawMessage `json:"request"`
	Result      json.RawMessage `json:"result"`
}
type Store struct {
	SchemaVersion int                 `json:"schemaVersion"`
	Tailnets      map[string]*Tailnet `json:"tailnets"`
	Operations    map[string]Receipt  `json:"operations"`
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
	OperationID string      `json:"operationId"`
	TailnetID   string      `json:"tailnetId"`
	Owner       string      `json:"owner"`
	ExpiresAtMs int64       `json:"expiresAtMs"`
	OrgBinding  *OrgBinding `json:"orgBinding,omitempty"`
}
type RedeemParams struct {
	OperationID          string            `json:"operationId"`
	Invite               InviteV2          `json:"invite"`
	ClientPublicByServer map[string]string `json:"clientPublicByServer,omitempty"`
	IDToken              string            `json:"idToken,omitempty"`
}

type inviteIdentify struct {
	V         int         `json:"v"`
	Op        string      `json:"op"`
	RequestID string      `json:"requestId"`
	Phase     string      `json:"phase"`
	Params    FetchParams `json:"params"`
}

type invitePeer struct {
	TailnetID         string `json:"tailnetId"`
	AuthorityDeviceID string `json:"authorityDeviceId"`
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
	OrgDeleted  bool   `json:"orgDeleted"`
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
	TailnetID             string   `json:"tailnetId"`
	Role                  string   `json:"role"`
	Revision              uint64   `json:"revision"`
	AuthorityDeviceID     string   `json:"authorityDeviceId"`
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
type Manager struct {
	mu                   sync.Mutex
	refreshMu            sync.Mutex
	localDetachMu        sync.Mutex
	path                 string
	unlock               func() error
	store                Store
	self                 Sender
	derive               Derive
	dial                 Dial
	changed              Changed
	leases               map[string]time.Time
	codes                map[string]string
	expanded             map[string]AnnounceParams
	quiescent            func() bool
	admissionDescription AdmissionDescriptionProvider
	orgInviteProvider    OrgInviteProvider
	closed               bool
	poisoned             bool
	suspended            map[string]bool
	timers               map[string]*time.Timer
	detachGeneration     map[string]uint64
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

func (m *Manager) SetOrgInviteProvider(provider OrgInviteProvider) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.orgInviteProvider = provider
}

func (m *Manager) Close() {
	m.localDetachMu.Lock()
	defer m.localDetachMu.Unlock()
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
