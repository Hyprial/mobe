// 成员请求须来自该成员登记的连接密钥。
// 数据连接的放行（connectionOfLocked）：成员行里登记了连接公钥时只认那一把；还没有登记时，
// 也认该设备当场证明过的那一把。成员行有效、本机有效和租约这几项核对都不变。
// rosterHost 是签名名单交换看到的成员表。名单里多出成员表没有的设备时，Unknown 让已有的
// 刷新立即取一次名册，因为放行仍以成员表为准。

package membership

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"io"
	"net"
	"reflect"
	"slices"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/addressbook"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/controllog"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/rosterexchange"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/signingkeys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/redeemproof"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/strictjson"
	"github.com/tailscale/tailcat"
	"go4.org/mem"
	"tailscale.com/types/key"
)

// Decode rejects duplicate keys at every depth, null values, unknown fields,
// malformed UTF-8 and trailing JSON. Required-field checks are separate.
func Decode(data []byte, v any) error {
	if len(data) > MaxFrame || !utf8.Valid(data) || strictjson.Decode(data, v) != nil {
		return fail("BAD_REQUEST")
	}
	return nil
}

func readControlFrame(r io.Reader) ([]byte, int, error) { return strictjson.Frame(r, MaxFrame) }
func requireFields(data []byte, t reflect.Type, exact bool) error {
	if strictjson.Fields(data, t, exact) != nil {
		return fail("BAD_REQUEST")
	}
	return nil
}
func decodeParams(data []byte, v any) error {
	return decodeFields(data, v, false)
}

func decodeFields(data []byte, v any, exact bool) error {
	if err := Decode(data, v); err != nil {
		return err
	}
	return requireFields(data, reflect.TypeOf(v), exact)
}
func ID(s string, max int) bool { return s != "" && len(s) <= max && utf8.ValidString(s) }
func validBareUID(s string) bool {
	return ID(s, 1024) && !strings.HasPrefix(s, "user:")
}
func validInviteBinding(boundOwner, boundSubject, boundClientPublic string, existingMember bool) bool {
	if !existingMember && boundOwner == "" && boundSubject == "" && boundClientPublic == "" {
		return true
	}
	return ID(boundOwner, 1024) && validBareUID(boundSubject) && public(boundClientPublic)
}
func validConsumedFields(owner, deviceID, peer, masterPublic, serverPublic string) bool {
	return ID(owner, 1024) &&
		ID(deviceID, 1024) &&
		public(peer) &&
		public(masterPublic) &&
		public(serverPublic) &&
		masterPublic != serverPublic &&
		peer != masterPublic &&
		peer != serverPublic
}
func validInviteDecision(d InviteDecision) bool {
	if d.BoundSubject != "" && !validBareUID(d.BoundSubject) {
		return false
	}
	if !ID(d.InviteID, 128) || !ID(d.Generation, 128) || !ID(d.TailnetID, 1024) || !ID(d.SpaceID, 1024) {
		return false
	}
	allEmpty := d.Owner == "" && d.DeviceID == "" && d.Peer == "" && d.MasterPublic == "" && d.ServerPublic == ""
	consumed := validConsumedFields(d.Owner, d.DeviceID, d.Peer, d.MasterPublic, d.ServerPublic)
	switch d.State {
	case InviteStateIssued, InviteStateExpired:
		return allEmpty
	case InviteStateRedeemed:
		return consumed
	case InviteStateWithdrawn:
		return allEmpty || consumed
	default:
		return false
	}
}

func validWithdrawResult(out WithdrawResult) bool {
	if !ID(out.TailnetID, 1024) || !ID(out.SpaceID, 1024) || !ID(out.InviteID, 128) || !ID(out.Generation, 128) ||
		out.State != InviteStateWithdrawn || !out.Withdrawn {
		return false
	}
	if out.Consumed {
		return validConsumedFields(out.Owner, out.DeviceID, out.Peer, out.MasterPublic, out.ServerPublic)
	}
	return out.Owner == "" && out.DeviceID == "" && out.Peer == "" && out.MasterPublic == "" && out.ServerPublic == ""
}

func validInviteDecisionsResult(out InviteDecisionsResult) bool {
	if out.Decisions == nil || len(out.Decisions) > MaxDecisionsPage {
		return false
	}
	var lastID string
	for _, row := range out.Decisions {
		if !validInviteDecision(row) || row.InviteID <= lastID || row.TailnetID != out.Decisions[0].TailnetID {
			return false
		}
		lastID = row.InviteID
	}
	return out.Next == "" || out.Next == lastID
}

func public(s string) bool {
	p, err := key.ParseNodePublicUntyped(mem.S(strings.TrimPrefix(s, "nodekey:")))
	return err == nil && !p.IsZero() && p.String() == s
}
func address(s, server string, empty bool) bool {
	if s == "" {
		return empty
	}
	info, err := tailcat.ParseAddr(tailcat.Addr(s))
	return err == nil && info.ServerPublic.String() == server
}
func validAuthority(a Authority) bool {
	return ID(a.Owner, 1024) && ID(a.DeviceID, 1024) && public(a.MasterPublic) && public(a.ServerPublic) && a.MasterPublic != a.ServerPublic && address(a.Address, a.ServerPublic, false) && a.ControlPort > 0 && a.ControlPort <= 65535
}
func validSender(s Sender) bool {
	return ID(s.Owner, 1024) && ID(s.DeviceID, 1024) && public(s.MasterPublic) && public(s.ServerPublic) && s.MasterPublic != s.ServerPublic && address(s.Address, s.ServerPublic, true)
}
func ValidErrorCode(code string) bool {
	if !ID(code, 128) {
		return false
	}
	for i := 0; i < len(code); i++ {
		c := code[i]
		if !((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_' || c == '-') {
			return false
		}
	}
	return true
}
func validInviteV3(inv InviteV3) bool {
	return inv.Version == 3 && ID(inv.TailnetID, 1024) && validAuthority(inv.Authority) && ID(inv.InviteID, 128) && ID(inv.Token, 1024) && inv.ExpiresAtMs > 0 && inv.ExpiresAtMs <= MaxNumber
}
func validPeerBinding(keys map[string]string, serverPublic, peer string, s Sender) bool {
	if peer == "" || !public(peer) || keys == nil || keys[serverPublic] != peer {
		return false
	}
	for srv, derived := range keys {
		if !public(srv) || !public(derived) || derived == s.MasterPublic || derived == s.ServerPublic {
			return false
		}
	}
	return true
}
func sameIdentity(m Member, s Sender) bool {
	return m.DeviceID == s.DeviceID && m.Owner == s.Owner && m.MasterPublic == s.MasterPublic && m.ServerPublic == s.ServerPublic
}

type requestLog struct {
	logf    func(string, ...any)
	noted   map[string]bool
	control *controllog.Log
}

func (m *Manager) SetControlLog(log *controllog.Log) { m.requests.control = log }

func (m *Manager) SetLog(logf func(string, ...any)) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.requests.logf, m.requests.noted = logf, map[string]bool{}
}

func (m *Manager) fromOwnDevice(tn *Tailnet, row Member, peer string) bool {
	if recorded := row.ClientPublicByServer[m.self.ServerPublic]; recorded != "" {
		return peer == recorded
	}
	if id := tn.TailnetID + "/" + row.DeviceID; m.requests.logf != nil && !m.requests.noted[id] {
		m.requests.noted[id] = true
		m.requests.logf("organization request from a device without a recorded key")
	}
	return true
}

type rosterHost struct{ *Manager }

func (h rosterHost) Org(id string) (rosterexchange.Org, bool) {
	m := h.Manager
	m.mu.Lock()
	defer m.mu.Unlock()
	tn := m.store.Tailnets[id]
	if tn == nil || tn.Closed || !m.activeIdentityLocked(tn) {
		return rosterexchange.Org{}, false
	}
	member := func(s Sender) rosterexchange.Member {
		return rosterexchange.Member{Owner: s.Owner, Device: s.DeviceID, MasterPublic: s.MasterPublic, ServerPublic: s.ServerPublic, Address: s.Address}
	}
	out := rosterexchange.Org{ID: id, Port: tn.Authority.ControlPort, Self: member(m.self),
		Master: m.proofKeys.master, Server: m.proofKeys.server, Keys: map[string]string{}, Gone: map[string]bool{},
		Manager: member(Sender{tn.Authority.Owner, tn.Authority.DeviceID, tn.Authority.MasterPublic, tn.Authority.ServerPublic, tn.Authority.Address}),
		Sole:    len(tn.pins()) == 1}
	for _, row := range tn.Members {
		if row.State != "active" {
			out.Gone[row.DeviceID] = true
		} else if row.DeviceID != m.self.DeviceID {
			out.Members = append(out.Members, member(Sender{row.Owner, row.DeviceID, row.MasterPublic, row.ServerPublic, row.Address}))
		}
	}
	for _, network := range m.store.Tailnets {
		for device, row := range network.Members {
			if row.State != "active" {
				continue
			}
			out.Keys[row.MasterPublic], out.Keys[row.ServerPublic] = device, device
			for _, derived := range row.ClientPublicByServer {
				out.Keys[derived] = device
			}
		}
	}
	return out, true
}

func (h rosterHost) Dial(ctx context.Context, org rosterexchange.Org, peer rosterexchange.Member) (net.Conn, error) {
	if h.dial == nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	return h.dial(ctx, Authority{peer.Owner, peer.Device, peer.MasterPublic, peer.ServerPublic, peer.Address, org.Port})
}

func (h rosterHost) Peers() []addressbook.Peer {
	h.mu.Lock()
	defer h.mu.Unlock()
	out := []addressbook.Peer{}
	for id, tn := range h.store.Tailnets {
		own, recorded := tn.Members[h.self.DeviceID].Address, tn.Authority.Address
		manages := isAuthority(tn.Authority, h.self)
		if !manages {
			recorded = own
		}
		for _, row := range tn.Members {
			if !tn.Closed && row.State == "active" && row.DeviceID != h.self.DeviceID {
				out = append(out, addressbook.Peer{Org: id, Missed: recorded != h.self.Address, Ready: !manages || own == h.self.Address,
					Member: rosterexchange.Member{Owner: row.Owner, Device: row.DeviceID, MasterPublic: row.MasterPublic, ServerPublic: row.ServerPublic, Address: row.Address}})
			}
		}
	}
	return out
}

func (h rosterHost) Moved(server string) {
	h.mu.Lock()
	defer h.mu.Unlock()
	for id, tn := range h.store.Tailnets {
		if !tn.Closed && !isAuthority(tn.Authority, h.self) && slices.ContainsFunc(tn.pins(), func(p Authority) bool { return p.ServerPublic == server }) {
			h.queueRosterLocked(id, pendingRoster{tn.Authority, tn.Revision + 1})
		}
	}
}

func (h rosterHost) Unknown(id string) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if tn := h.store.Tailnets[id]; tn != nil && !isAuthority(tn.Authority, h.self) {
		h.queueRosterLocked(id, pendingRoster{tn.Authority, tn.Revision + 1})
	}
}

func (m *Manager) SetDisconnect(disconnect func([]string)) { m.roster.SetDisconnect(disconnect) }

func (m *Manager) SignedRosterDamaged() bool { return m.roster.Damaged() }

func (m *Manager) signedRoster(r Request) (json.RawMessage, error) {
	data, err := m.roster.Local(r.Op, r.Params)
	if err != nil {
		return nil, fail(err.Error())
	}
	return data, nil
}

func (m *Manager) connectionOfLocked(tailnetID string, row Member, public string) bool {
	recorded := row.ClientPublicByServer[m.self.ServerPublic]
	return recorded == public ||
		recorded == "" && m.roster.Proved(tailnetID, row.DeviceID, row.MasterPublic, row.ServerPublic, public)
}

func isAuthority(a Authority, s Sender) bool {
	return a.DeviceID == s.DeviceID && a.Owner == s.Owner && a.MasterPublic == s.MasterPublic && a.ServerPublic == s.ServerPublic
}
func validateMembership[I any](s membershipStore[I], validInvites func(*storedTailnet[I]) bool, validReceipt func(*storedTailnet[I], Receipt) bool) error {
	if s.SchemaVersion != 1 || s.Tailnets == nil || s.Operations == nil {
		return fail("MEMBERSHIP_STORE_INVALID")
	}
	identities := map[string]Member{}
	keys := map[string]string{}
	for id, tn := range s.Tailnets {
		if tn == nil || id != tn.TailnetID || !ID(id, 1024) || !validAuthority(tn.Authority) || tn.Revision > MaxNumber || tn.Members == nil || tn.Invites == nil || !tn.Migration.Completed || (tn.Migration.Source != "new" && tn.Migration.Source != "directory-0.5.5") {
			return fail("MEMBERSHIP_STORE_INVALID")
		}
		if len(tn.Members) > 1024 {
			return fail("MEMBERSHIP_LIMIT_EXCEEDED")
		}
		for device, m := range tn.Members {
			if device != m.DeviceID || !validSender(Sender{m.Owner, m.DeviceID, m.MasterPublic, m.ServerPublic, m.Address}) || m.ClientPublicByServer == nil || m.Revision < 1 || m.Revision > tn.Revision || (m.State != "active" && m.State != "tombstone") {
				return fail("MEMBERSHIP_STORE_INVALID")
			}
			if m.State == "tombstone" {
				if m.Address != "" || len(m.ClientPublicByServer) > 0 {
					return fail("MEMBERSHIP_STORE_INVALID")
				}
				continue
			}
			if prev, ok := identities[device]; ok && (prev.Owner != m.Owner || prev.MasterPublic != m.MasterPublic || prev.ServerPublic != m.ServerPublic) {
				return fail("MEMBER_CONFLICT")
			}
			identities[device] = m
			all := []string{m.MasterPublic, m.ServerPublic}
			for server, derived := range m.ClientPublicByServer {
				if !public(server) || !public(derived) || derived == m.MasterPublic || derived == m.ServerPublic {
					return fail("MEMBER_CONFLICT")
				}
				all = append(all, derived)
			}
			for _, k := range all {
				if other, ok := keys[k]; ok && other != device {
					return fail("MEMBER_CONFLICT")
				}
				keys[k] = device
			}
		}
		if !validInvites(tn) {
			return fail("MEMBERSHIP_STORE_INVALID")
		}
		if tn.Revision > 0 && !tn.Closed {
			found := false
			for i, id := range tn.authorityIDs() {
				if tn.Members[id].State != "active" || i > 0 && id <= tn.authorityIDs()[i-1] {
					return fail("MEMBERSHIP_STORE_INVALID")
				}
				if id == tn.Authority.DeviceID {
					found = true
				}
			}
			if !found {
				return fail("MEMBERSHIP_STORE_INVALID")
			}
			a, ok := tn.Members[tn.Authority.DeviceID]
			if !ok || a.State != "active" || !isAuthority(tn.Authority, Sender{a.Owner, a.DeviceID, a.MasterPublic, a.ServerPublic, a.Address}) {
				return fail("MEMBERSHIP_STORE_INVALID")
			}
		}
		if tn.Closed && (tn.ClosedAtMs <= 0 || tn.ClosedAtMs > MaxNumber) {
			return fail("MEMBERSHIP_STORE_INVALID")
		}
	}
	for id, receipt := range s.Operations {
		if id != receipt.OperationID || !ID(id, 128) || s.Tailnets[receipt.TailnetID] == nil || !json.Valid(receipt.Request) {
			return fail("MEMBERSHIP_STORE_INVALID")
		}
		if !validReceipt(s.Tailnets[receipt.TailnetID], receipt) {
			return fail("MEMBERSHIP_STORE_INVALID")
		}
	}
	return nil
}

func validateDecisionStore(s membershipStore[InvitationRecord]) error {
	return validateMembership(s, validInvitationRecords, validDecisionReceipt)
}

func validInvitationRecords(tn *storedTailnet[InvitationRecord]) bool {
	seen := make(map[string]bool, len(tn.Invites))
	for id, r := range tn.Invites {
		if _, err := r.decision(tn.TailnetID, id); err != nil || seen[r.Generation] {
			return false
		}
		seen[r.Generation] = true
		if !r.validProjection() {
			return false
		}
		if r.DeviceID != "" {
			member, ok := tn.Members[r.DeviceID]
			if !ok || member.Owner != r.Owner || member.MasterPublic != r.MasterPublic || member.ServerPublic != r.ServerPublic {
				return false
			}
		}
	}
	return true
}

type createResult struct {
	Invite InviteV3 `json:"invite"`
}

type invitationRequest struct {
	Op     string          `json:"op"`
	Params json.RawMessage `json:"params"`
	Sender Sender          `json:"sender"`
}

func verifyRedemption(frame []byte, requestID string, server key.NodePrivate, deviceKey string, c redeemproof.Context) error {
	var proof proofFrame
	if DecodeFields(frame, &proof) != nil || proof.Op != "invite-proof" || proof.RequestID != requestID {
		return fail("BAD_REQUEST")
	}
	if proof.V != PeerVersion {
		return fail("PEER_UPGRADE_REQUIRED")
	}
	mac, ok := decodeProofBytes(proof.MAC)
	if !ok {
		return fail("INVITE_INVALID")
	}
	if deviceKey != "" {
		c.MasterPublic = ""
		if c.Peer != deviceKey || !redeemproof.VerifyDevice(server, c, mac) {
			return fail("INVITE_INVALID")
		}
	} else if !redeemproof.Verify(server, c, mac) {
		return fail("INVITE_INVALID")
	}
	return nil
}

func validRedemptionRoster(data json.RawMessage, p RedeemParams, s Sender) bool {
	var out Roster
	if decodeParams(data, &out) != nil || out.DeviceID != s.DeviceID || out.TailnetID != p.Invite.TailnetID ||
		out.Authority != p.Invite.Authority || out.Closed || out.Revision == 0 || out.Revision > MaxNumber {
		return false
	}
	server := out.Authority.ServerPublic
	for _, member := range out.Members {
		if member.DeviceID == s.DeviceID {
			return member.State == "active" && sameIdentity(member, s) && member.ClientPublicByServer[server] == p.ClientPublicByServer[server]
		}
	}
	return false
}

func validDecisionReceipt(tn *storedTailnet[InvitationRecord], r Receipt) bool {
	if r.Op == projectOp || r.Op == invalidateOp {
		return validProjectionReceipt(tn, r)
	}
	if r.Op == confirmOp {
		return validConfirmationReceipt(tn, r)
	}
	if r.Op != "invite-create" && r.Op != "invite-withdraw" && r.Op != "invite-redeem" {
		return ValidateResult(r.Op, r.Result) == nil
	}
	var req invitationRequest
	if decodeParams(r.Request, &req) != nil || req.Op != r.Op || !validSender(req.Sender) || req.Sender.Address != "" || len(r.Result) > maxResultBytes {
		return false
	}
	if r.Op == "invite-redeem" {
		var p RedeemParams
		if decodeParams(req.Params, &p) != nil || !validInviteV3(p.Invite) || p.OperationID != r.OperationID || p.Invite.TailnetID != r.TailnetID {
			return false
		}
		row, ok := tn.Invites[p.Invite.InviteID]
		return ok && row.Token == p.Invite.Token && row.ExpiresAtMs == p.Invite.ExpiresAtMs && sameInviteClaim(row.Invite, req.Sender) &&
			len(p.ClientPublicByServer) == 1 && p.ClientPublicByServer[p.Invite.Authority.ServerPublic] == row.Peer &&
			validRedemptionRoster(r.Result, p, req.Sender)
	}
	if r.Op == "invite-create" {
		var p CreateParams
		var out createResult
		if decodeParams(req.Params, &p) != nil || decodeParams(r.Result, &out) != nil || !validInviteV3(out.Invite) {
			return false
		}
		inv := out.Invite
		row, ok := tn.Invites[inv.InviteID]
		return ok && p.OperationID == r.OperationID && p.TailnetID == r.TailnetID && inv.TailnetID == r.TailnetID &&
			isAuthority(inv.Authority, req.Sender) && row.Generation == r.OperationID && row.Token == inv.Token &&
			row.ExpiresAtMs == inv.ExpiresAtMs && row.ExpiresAtMs == p.ExpiresAtMs && row.SpaceID == p.SpaceID &&
			row.BoundOwner == p.BoundOwner && row.BoundSubject == p.BoundSubject && row.BoundClientPublic == p.BoundClientPublic &&
			row.ExistingMember == p.ExistingMember
	}
	var p WithdrawParams
	var out WithdrawResult
	if decodeParams(req.Params, &p) != nil || decodeParams(r.Result, &out) != nil || !validWithdrawResult(out) {
		return false
	}
	row, ok := tn.Invites[p.InviteID]
	return ok && p.OperationID == r.OperationID && p.TailnetID == r.TailnetID && p.Generation == row.Generation &&
		row.State == InviteStateWithdrawn && out == row.withdrawResult(r.TailnetID)
}

const maxResultBytes = MaxFrame - 1024

func bounded(v any) (json.RawMessage, error) {
	b := marshal(v)
	if len(b) > maxResultBytes {
		return nil, fail("MEMBERSHIP_LIMIT_EXCEEDED")
	}
	return b, nil
}

func DecodeFields(data []byte, v any) error { return decodeParams(data, v) }
func (out DMRoster) fingerprint() string {
	out.Revision, out.SigningRevision, out.SigningKeys = "", "", nil
	out.Members = append([]dmMember(nil), out.Members...)
	for i := range out.Members {
		out.Members[i].Revision = ""
	}
	digest := sha256.Sum256(marshal(out))
	return hex.EncodeToString(digest[:])
}

func decodeDMRoster(data []byte) (DMRoster, error) {
	var out DMRoster
	if decodeFields(data, &out, true) != nil || !ID(out.TailnetID, 1024) || !ID(out.SpaceID, 1024) ||
		!ID(out.AuthorityDeviceID, 1024) || out.TailnetRevision == 0 || out.TailnetRevision > MaxNumber ||
		len(out.ScopeRevision) != 64 || len(out.Members) == 0 || len(out.Members) > 1024 || out.Revision != out.fingerprint() {
		return out, fail("BAD_REQUEST")
	}
	if _, err := hex.DecodeString(out.ScopeRevision); err != nil {
		return out, fail("BAD_REQUEST")
	}
	last := ""
	found := false
	bySeat := map[string]string{}
	byUID := map[string]string{}
	for _, row := range out.Members {
		if !ID(row.DeviceID, 1024) || row.DeviceID <= last || !ID(row.Owner, 1024) || !strings.HasPrefix(row.UID, "u.") ||
			!validBareUID(strings.TrimPrefix(row.UID, "u.")) || !public(row.MasterPublic) || !public(row.ServerPublic) ||
			row.MasterPublic == row.ServerPublic || row.State != "active" || row.Revision != out.Revision ||
			!ID(row.AddedAt, 1024) || !ID(row.ACLAddedAt, 1024) {
			return out, fail("BAD_REQUEST")
		}
		if (bySeat[row.AddedAt] != "" && bySeat[row.AddedAt] != row.UID) || (byUID[row.UID] != "" && byUID[row.UID] != row.AddedAt) {
			return out, fail("MEMBER_CONFLICT")
		}
		bySeat[row.AddedAt], byUID[row.UID] = row.UID, row.AddedAt
		found = found || row.DeviceID == out.AuthorityDeviceID
		last = row.DeviceID
	}
	if !found {
		return out, fail("AUTHORITY_PIN_MISMATCH")
	}
	return out, out.checkSigningKeys(data)
}

func (out DMRoster) checkSigningKeys(data []byte) error {
	var sent struct {
		Revision json.RawMessage `json:"signingRevision"`
		Keys     json.RawMessage `json:"signingKeys"`
	}
	if json.Unmarshal(data, &sent) != nil {
		return fail("BAD_REQUEST")
	}
	if sent.Revision == nil && sent.Keys == nil {
		return nil
	}
	if out.SigningKeys == nil {
		return fail("BAD_REQUEST")
	}
	last, members := "", map[string]bool{}
	for _, row := range out.Members {
		members[row.DeviceID] = true
	}
	for _, key := range *out.SigningKeys {
		if key.DeviceID <= last || !members[key.DeviceID] || !key.key().Valid() {
			return fail("BAD_REQUEST")
		}
		last = key.DeviceID
	}
	if out.SigningRevision != signingRevision(out.TailnetID, out.SpaceID, *out.SigningKeys) {
		return fail("BAD_REQUEST")
	}
	return nil
}

func (m *Manager) acceptDMRoster(ctx context.Context, params DMRosterParams, pin Authority, network *signingkeys.Network, out DMRoster) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	tn := m.store.Tailnets[params.TailnetID]
	if tn == nil || tn.Authority != pin {
		return fail("AUTHORITY_PIN_MISMATCH")
	}
	if err := m.dmRosterAccessLocked(tn); err != nil {
		return err
	}
	if ctx.Err() != nil {
		return fail("AUTHORITY_UNREACHABLE")
	}
	if err := checkDMDevices(tn, out, m.self.DeviceID); err != nil {
		if out.TailnetRevision > tn.Revision {
			return &rosterBehind{err, tn.TailnetID, pendingRoster{pin, out.TailnetRevision}}
		}
		return err
	}
	if (out.SigningKeys != nil) != params.SigningKeys {
		return fail("BAD_REQUEST")
	}
	m.noteOwnKeyLocked(out, network)
	return nil
}

func checkDMDevices(tn *Tailnet, out DMRoster, requester string) error {
	if tn.Revision != out.TailnetRevision {
		return fail("ROSTER_ROLLBACK")
	}
	found := false
	for _, row := range out.Members {
		member, ok := tn.Members[row.DeviceID]
		if !ok || member.State != "active" || member.Owner != row.Owner || member.MasterPublic != row.MasterPublic || member.ServerPublic != row.ServerPublic {
			return fail("MEMBER_CONFLICT")
		}
		found = found || row.DeviceID == requester
	}
	if !found {
		return fail("MEMBER_UNKNOWN")
	}
	return nil
}

func ValidateResult(op string, data []byte) error {
	var value any
	switch op {
	case "replica-offer":
		value = &replicaReply{}
	case "replica-allow":
		value = &Authority{}
	case "authority-set":
		value = &AuthoritySetParams{}
	case "membership-init":
		value = &struct {
			TailnetID   string `json:"tailnetId"`
			Revision    uint64 `json:"revision"`
			Initialized bool   `json:"initialized"`
		}{}
	case "roster-fetch":
		value = &Roster{}
	case projectOp, invalidateOp:
		var result ProjectionResult
		if decodeFields(data, &result, true) != nil || result.Active != (op == projectOp) || result.Revision == 0 || result.Revision > MaxNumber {
			return fail("BAD_REQUEST")
		}
		return nil
	case previewOp:
		var result PreviewResult
		if decodeFields(data, &result, true) != nil || strings.TrimSpace(result.Name) == "" || !ID(result.SpaceID, 1024) || result.ExpiresAtMs <= 0 || result.ExpiresAtMs > MaxNumber {
			return fail("BAD_REQUEST")
		}
		raw, err := base64.RawURLEncoding.DecodeString(result.Proof)
		if err != nil || len(raw) != 64 {
			return fail("BAD_REQUEST")
		}
		return nil
	case "invite-redeem", confirmOp:
		value = &Roster{}
	case "member-announce":
		value = &announceResult{}
	case "member-revoke":
		value = &RevokeResult{}
	case "membership-status":
		value = &Status{}
	case dmRosterOp:
		_, err := decodeDMRoster(data)
		return err
	case "signed-roster-put", "signed-roster-get":
		if !rosterexchange.ValidResult(op, data) {
			return fail("BAD_REQUEST")
		}
		return nil
	case signingKeySetOp:
		var result signingkeys.Key
		if decodeFields(data, &result, true) != nil || !result.Valid() {
			return fail("BAD_REQUEST")
		}
		return nil
	case memberSigningKeyOp:
		var result SigningKey
		if decodeFields(data, &result, true) != nil || !ID(result.DeviceID, 1024) || !result.key().Valid() {
			return fail("BAD_REQUEST")
		}
		return nil
	case "invite-decisions":
		var out InviteDecisionsResult
		if decodeFields(data, &out, true) != nil || !validInviteDecisionsResult(out) {
			return fail("BAD_REQUEST")
		}
		return nil
	case "invite-withdraw":
		var out WithdrawResult
		if decodeFields(data, &out, true) != nil || !validWithdrawResult(out) {
			return fail("BAD_REQUEST")
		}
		return nil
	case "invite-create":
		var out struct {
			Invite InviteV3 `json:"invite"`
		}
		if err := decodeParams(data, &out); err != nil {
			return err
		}
		if !validInviteV3(out.Invite) {
			return fail("BAD_REQUEST")
		}
		return nil
	case "authority-repin":
		value = &struct {
			TailnetID       string `json:"tailnetId"`
			Revision        uint64 `json:"revision"`
			BackupPath      string `json:"backupPath"`
			RestartRequired bool   `json:"restartRequired"`
		}{}
	case "tailnet-shutdown":
		value = &struct {
			TailnetID   string `json:"tailnetId"`
			Revision    uint64 `json:"revision"`
			Closed      bool   `json:"closed"`
			ClosedAtMs  int64  `json:"closedAtMs"`
			BackupPath  string `json:"backupPath"`
			Propagation string `json:"propagation"`
		}{}
	case "tailnet-forget":
		value = &struct {
			TailnetID string `json:"tailnetId"`
			Forgotten bool   `json:"forgotten"`
		}{}
	default:
		return fail("BAD_REQUEST")
	}
	if op == "roster-fetch" || (op == "invite-redeem" || op == confirmOp) {
		var fields map[string]json.RawMessage
		json.Unmarshal(data, &fields)
		_, device := fields["deviceId"]
		if device != (op == "invite-redeem" || op == confirmOp) {
			return fail("BAD_REQUEST")
		}
	}
	return decodeParams(data, value)
}
func IsOp(op string) bool {
	switch op {
	case "replica-offer", "replica-allow", "authority-set", "membership-init", "roster-fetch", "member-announce", "member-revoke", "membership-status", "invite-create", "invite-redeem", "authority-repin", "tailnet-shutdown", "tailnet-forget", "invite-withdraw", "invite-decisions", projectOp, invalidateOp, previewOp, confirmOp, dmRosterOp, signingKeySetOp, memberSigningKeyOp, "signed-roster-put", "signed-roster-get":
		return true
	}
	return false
}
func Parse(data []byte, remote bool) (Request, error) {
	version := ProtocolVersion
	if remote {
		version = PeerVersion
	}
	return parseVersion(data, remote, version)
}

func parseVersion(data []byte, remote bool, version int) (Request, error) {
	var r Request
	if err := Decode(data, &r); err != nil {
		return r, err
	}
	exact := (!remote && version == ProtocolVersion) || r.Op == "invite-withdraw" || r.Op == dmRosterOp || r.Op == memberSigningKeyOp || checkOp(r.Op)
	if err := requireFields(data, reflect.TypeOf(Request{}), exact); err != nil {
		return r, err
	}
	var envelope map[string]json.RawMessage
	json.Unmarshal(data, &envelope)
	if !remote && envelope["sender"] != nil {
		return r, fail("BAD_REQUEST")
	}
	if strictjson.Integers(r.Params, MaxNumber) != nil {
		return r, fail("BAD_REQUEST")
	}
	if r.V != version {
		code := "SIDECAR_PROTOCOL_MISMATCH"
		if remote {
			code = "PEER_UPGRADE_REQUIRED"
		}
		return r, fail(code)
	}
	if !IsOp(r.Op) || !ID(r.RequestID, 128) {
		return r, fail("BAD_REQUEST")
	}
	if remote {
		if r.Sender == nil || !validSender(*r.Sender) {
			return r, fail("BAD_REQUEST")
		}
		switch r.Op {
		case "replica-offer", "roster-fetch", "member-announce", "member-revoke", "invite-redeem", previewOp, confirmOp, dmRosterOp, memberSigningKeyOp:
		default:
			return r, fail("AUTHORITY_REQUIRED")
		}
	} else if r.Sender != nil || r.Op == memberSigningKeyOp {
		return r, fail("BAD_REQUEST")
	}
	var p any
	switch r.Op {
	case "replica-offer":
		if remote {
			p = &replicaSnapshot{}
		} else {
			p = &replicaOffer{}
		}
	case "replica-allow":
		p = &replicaAllow{}
	case "authority-set":
		p = &AuthoritySetParams{}
	case "membership-init":
		p = &InitParams{}
	case "roster-fetch":
		p = &FetchParams{}
	case "member-announce":
		p = &AnnounceParams{}
	case "member-revoke":
		p = &RevokeParams{}
	case "membership-status":
		p = &struct {
			TailnetID string `json:"tailnetId,omitempty"`
		}{}
	case "invite-create":
		p = &CreateParams{}
	case "invite-decisions":
		p = &DecisionsParams{}
	case "invite-withdraw":
		p = &WithdrawParams{}
	case projectOp, invalidateOp:
		p = &ProjectionParams{}
	case previewOp, confirmOp:
		p = &CheckParams{}
	case "invite-redeem":
		p = &RedeemParams{}
	case "authority-repin":
		p = &RepinParams{}
	case "tailnet-shutdown":
		p = &ShutdownParams{}
	case "tailnet-forget":
		p = &ForgetParams{}
	case dmRosterOp:
		p = &DMRosterParams{}
	case signingKeySetOp:
		p = &signingkeys.Key{}
	case memberSigningKeyOp:
		p = &SigningKeyParams{}
	case "signed-roster-put":
		p = &rosterexchange.PutParams{}
	case "signed-roster-get":
		p = &rosterexchange.GetParams{}
	}
	if err := decodeFields(r.Params, p, exact); err != nil {
		return r, err
	}
	if create, ok := p.(*CreateParams); ok && (!ID(create.SpaceID, 1024) ||
		!validInviteBinding(create.BoundOwner, create.BoundSubject, create.BoundClientPublic, create.ExistingMember)) {
		return r, fail("BAD_REQUEST")
	}
	if redeem, ok := p.(*RedeemParams); ok && (!ID(redeem.Invite.TailnetID, 1024) || !ID(redeem.Invite.InviteID, 128) || !ID(redeem.Invite.Token, 1024)) {
		return r, fail("BAD_REQUEST")
	}
	var fields map[string]json.RawMessage
	json.Unmarshal(r.Params, &fields)
	if exact {
		switch params := p.(type) {
		case *DMRosterParams:
			if !ID(params.SpaceID, 1024) || (fields["signingKeys"] != nil && !params.SigningKeys) {
				return r, fail("BAD_REQUEST")
			}
		case *signingkeys.Key:
			if !params.Valid() {
				return r, fail("BAD_REQUEST")
			}
		case *SigningKeyParams:
			if !params.key().Valid() {
				return r, fail("BAD_REQUEST")
			}
		case *ProjectionParams:
			if !validProjection(*params, r.Op, fields) {
				return r, fail("BAD_REQUEST")
			}
		case *CheckParams:
			if !validCheck(*params, r.Op, fields) {
				return r, fail("BAD_REQUEST")
			}
		case *CreateParams:
			bound := fields["boundOwner"] != nil || fields["boundSubject"] != nil || fields["boundClientPublic"] != nil
			if bound && params.BoundOwner == "" {
				return r, fail("BAD_REQUEST")
			}
		case *DecisionsParams:
			if fields["after"] != nil && !ID(params.After, 128) {
				return r, fail("BAD_REQUEST")
			}
		case *WithdrawParams:
			if !ID(params.InviteID, 128) || !ID(params.Generation, 128) {
				return r, fail("BAD_REQUEST")
			}
		}
	}
	if op, ok := fields["operationId"]; ok {
		var s string
		json.Unmarshal(op, &s)
		if !ID(s, 128) {
			return r, fail("BAD_REQUEST")
		}
	}
	if tn, ok := fields["tailnetId"]; ok {
		var s string
		json.Unmarshal(tn, &s)
		if !ID(s, 1024) {
			return r, fail("BAD_REQUEST")
		}
	}
	if exchangeOp(r.Op) {
		_, has := fields["clientPublicByServer"]
		if has != remote {
			return r, fail("BAD_REQUEST")
		}
	}
	return r, nil
}
func validDigest(s string) bool {
	_, err := hex.DecodeString(s)
	return len(s) == 64 && strings.ToLower(s) == s && err == nil
}

func validProjection(p ProjectionParams, op string, fields map[string]json.RawMessage) bool {
	if !ID(p.Generation, 128) || !ID(p.SpaceID, 1024) || !ID(p.InviteID, 128) || p.Expected >= MaxNumber {
		return false
	}
	if op == projectOp {
		return validDigest(p.Digest) && ID(p.ACL, 1024) && strings.TrimSpace(p.Name) != ""
	}
	return fields["name"] == nil && fields["inviteDigest"] == nil && fields["aclSpaceId"] == nil
}

func validCheck(p CheckParams, op string, fields map[string]json.RawMessage) bool {
	if !validInviteV3(p.Invite) || !validDigest(p.Digest) {
		return false
	}
	if op == previewOp {
		return fields["proof"] == nil && fields["operationId"] == nil
	}
	raw, err := base64.RawURLEncoding.DecodeString(p.Proof)
	return err == nil && len(raw) == 64 && ID(p.OperationID, 128)
}

func validProjectionReceipt(tn *Tailnet, r Receipt) bool {
	var req invitationRequest
	var p ProjectionParams
	var out ProjectionResult
	if decodeParams(r.Request, &req) != nil || req.Op != r.Op || !isAuthority(tn.Authority, req.Sender) || decodeFields(req.Params, &p, true) != nil || decodeFields(r.Result, &out, true) != nil {
		return false
	}
	row, ok := tn.Invites[p.InviteID]
	var fields map[string]json.RawMessage
	json.Unmarshal(req.Params, &fields)
	return ok && validProjection(p, r.Op, fields) && p.OperationID == r.OperationID && p.TailnetID == tn.TailnetID && p.Generation == row.Generation && p.SpaceID == row.SpaceID && out.Revision <= row.Projection.Revision && out == (ProjectionResult{p.TailnetID, p.SpaceID, p.InviteID, p.Generation, p.Expected + 1, r.Op == projectOp})
}

type confirmationReceipt struct {
	InviteID    string       `json:"inviteId"`
	Generation  string       `json:"generation"`
	OperationID string       `json:"operationId"`
	Peer        string       `json:"peer"`
	Confirmed   Confirmation `json:"confirmedV1"`
}

func validConfirmationReceipt(tn *Tailnet, r Receipt) bool {
	var req invitationRequest
	var p confirmationReceipt
	if decodeParams(r.Request, &req) != nil || req.Op != r.Op || !validSender(req.Sender) || req.Sender.Address != "" || decodeFields(req.Params, &p, true) != nil {
		return false
	}
	row, ok := tn.Invites[p.InviteID]
	return ok && row.Confirmed != nil && *row.Confirmed == p.Confirmed && p.OperationID == r.OperationID && row.Generation == p.Generation && p.Peer == row.Peer && sameInviteClaim(row.Invite, req.Sender) && validRedemptionRoster(r.Result, RedeemParams{Invite: InviteV3{Authority: tn.Authority, TailnetID: tn.TailnetID}, ClientPublicByServer: map[string]string{tn.Authority.ServerPublic: row.Peer}}, req.Sender)
}

func (r InvitationRecord) validProjection() bool {
	p := r.Projection
	if p.Revision == 0 {
		return p == (Projection{}) && r.Confirmed == nil
	}
	if r.BoundOwner != "" || r.ExistingMember || p.Revision > MaxNumber || (p.Active && r.State == InviteStateWithdrawn) {
		return false
	}
	if (p.Active || p.Digest != "" || p.Name != "" || p.ACL != "") && (!validDigest(p.Digest) || !ID(p.ACL, 1024) || strings.TrimSpace(p.Name) == "") {
		return false
	}
	if c := r.Confirmed; c != nil {
		return r.DeviceID != "" && c.Revision > 0 && c.Revision <= p.Revision && (!p.Active || c.Revision == p.Revision) && c.ExpiresAtMs == r.ExpiresAtMs && c.Digest == p.Digest && c.ACL == p.ACL
	}
	return true
}

var rosterRetryDelays = [...]time.Duration{2 * time.Second, 4 * time.Second, 8 * time.Second}

type rosterRetry struct {
	tries int
	due   time.Time
}
