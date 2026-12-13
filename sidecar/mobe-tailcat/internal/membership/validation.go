package membership

import (
	"bytes"
	"encoding/json"
	"io"
	"reflect"
	"strconv"
	"strings"
	"unicode/utf8"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/redeemproof"
	"github.com/tailscale/tailcat"
	"go4.org/mem"
	"tailscale.com/types/key"
)

// Decode rejects duplicate keys at every depth, null values, unknown fields,
// malformed UTF-8 and trailing JSON. Required-field checks are separate.
func Decode(data []byte, v any) error {
	if len(data) > MaxFrame || !utf8.Valid(data) {
		return fail("BAD_REQUEST")
	}
	d := json.NewDecoder(bytes.NewReader(data))
	d.UseNumber()
	if err := uniqueValue(d); err != nil {
		return fail("BAD_REQUEST")
	}
	if _, err := d.Token(); err != io.EOF {
		return fail("BAD_REQUEST")
	}
	d = json.NewDecoder(bytes.NewReader(data))
	d.DisallowUnknownFields()
	if d.Decode(v) != nil {
		return fail("BAD_REQUEST")
	}
	return nil
}
func uniqueValue(d *json.Decoder) error {
	token, err := d.Token()
	if err != nil {
		return err
	}
	delim, ok := token.(json.Delim)
	if !ok {
		return nil
	}
	if delim == '{' {
		seen := map[string]bool{}
		for d.More() {
			k, err := d.Token()
			if err != nil {
				return err
			}
			s, ok := k.(string)
			if !ok || seen[s] {
				return fail("BAD_REQUEST")
			}
			seen[s] = true
			if err = uniqueValue(d); err != nil {
				return err
			}
		}
	} else if delim == '[' {
		for d.More() {
			if err := uniqueValue(d); err != nil {
				return err
			}
		}
	} else {
		return fail("BAD_REQUEST")
	}
	_, err = d.Token()
	return err
}
func required(data []byte, t reflect.Type) error {
	return requireFields(data, t, false)
}

func requireFields(data []byte, t reflect.Type, exact bool) error {
	if t.Kind() == reflect.Pointer && bytes.Equal(bytes.TrimSpace(data), []byte("null")) {
		return nil
	}
	if t.Kind() == reflect.Pointer {
		t = t.Elem()
	}
	if bytes.Equal(bytes.TrimSpace(data), []byte("null")) {
		return fail("BAD_REQUEST")
	}
	switch t.Kind() {
	case reflect.Struct:
		var obj map[string]json.RawMessage
		if json.Unmarshal(data, &obj) != nil || obj == nil {
			return fail("BAD_REQUEST")
		}
		for i := 0; i < t.NumField(); i++ {
			f := t.Field(i)
			if f.Anonymous && f.Type.Kind() == reflect.Struct && f.Tag.Get("json") == "" {
				if err := required(data, f.Type); err != nil {
					return err
				}
				continue
			}
			tag := strings.Split(f.Tag.Get("json"), ",")
			raw, ok := obj[tag[0]]
			if !ok {
				if len(tag) > 1 && tag[1] == "omitempty" {
					continue
				}
				return fail("BAD_REQUEST")
			}
			if err := requireFields(raw, f.Type, exact); err != nil {
				return err
			}
			if exact {
				delete(obj, tag[0])
			}
		}
		if exact && len(obj) != 0 {
			return fail("BAD_REQUEST")
		}
	case reflect.Slice:
		if t.Elem().Kind() == reflect.Uint8 {
			return nil
		}
		var a []json.RawMessage
		if json.Unmarshal(data, &a) != nil {
			return fail("BAD_REQUEST")
		}
		for _, r := range a {
			if err := requireFields(r, t.Elem(), exact); err != nil {
				return err
			}
		}
	case reflect.Map:
		var obj map[string]json.RawMessage
		if json.Unmarshal(data, &obj) != nil || obj == nil {
			return fail("BAD_REQUEST")
		}
		for _, r := range obj {
			if err := requireFields(r, t.Elem(), exact); err != nil {
				return err
			}
		}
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
func validInviteBinding(boundOwner, boundSubject, boundClientPublic string) bool {
	if boundOwner == "" && boundSubject == "" && boundClientPublic == "" {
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
func (p MemberAdmitParams) Valid() bool {
	return ID(p.TailnetID, 1024) && ID(p.SpaceID, 1024) && ID(p.InviteID, 128) && ID(p.Owner, 1024) && ID(p.DeviceID, 1024) && public(p.Peer)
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
func validateInvite(inviteID string, invite Invite, tn *Tailnet) bool {
	if inviteID != invite.InviteID || !ID(inviteID, 128) || !ID(invite.Token, 1024) || invite.ExpiresAtMs < 0 || invite.ExpiresAtMs > MaxNumber {
		return false
	}
	if invite.SpaceID == "" {
		if !ID(invite.Owner, 1024) || invite.Peer != "" || invite.MasterPublic != "" || invite.ServerPublic != "" || invite.BoundOwner != "" || invite.BoundSubject != "" || invite.BoundClientPublic != "" {
			return false
		}
		if invite.State != "issued" && invite.State != "redeemed" && invite.State != "revoked" {
			return false
		}
		if invite.State == "redeemed" {
			return ID(invite.DeviceID, 1024)
		}
		return invite.DeviceID == "" || ID(invite.DeviceID, 1024)
	}
	if !ID(invite.SpaceID, 1024) || !validInviteBinding(invite.BoundOwner, invite.BoundSubject, invite.BoundClientPublic) {
		return false
	}
	allEmpty := invite.Owner == "" && invite.DeviceID == "" && invite.Peer == "" && invite.MasterPublic == "" && invite.ServerPublic == ""
	claimValid := ID(invite.Owner, 1024) && ID(invite.DeviceID, 1024) && public(invite.Peer) && public(invite.MasterPublic) && public(invite.ServerPublic) && invite.MasterPublic != invite.ServerPublic && invite.Peer != invite.MasterPublic && invite.Peer != invite.ServerPublic
	bindingMatchesClaim := invite.BoundOwner == "" || (invite.Owner == invite.BoundOwner && invite.Peer == invite.BoundClientPublic)
	switch invite.State {
	case "issued":
		return allEmpty
	case "claimed":
		return claimValid && bindingMatchesClaim
	case "redeemed":
		if !claimValid || !bindingMatchesClaim {
			return false
		}
		_, ok := tn.Members[invite.DeviceID]
		return ok
	case "revoked":
		return allEmpty || (claimValid && bindingMatchesClaim)
	default:
		return false
	}
}
func validateLegacyInviteCreateResult(data []byte) error {
	var out struct {
		Invite struct {
			Version     int       `json:"version"`
			TailnetID   string    `json:"tailnetId"`
			Authority   Authority `json:"authority"`
			InviteID    string    `json:"inviteId"`
			Token       string    `json:"token"`
			Owner       string    `json:"owner"`
			ExpiresAtMs int64     `json:"expiresAtMs"`
		} `json:"invite"`
	}
	if err := decodeParams(data, &out); err != nil {
		return err
	}
	inv := out.Invite
	if inv.Version != 2 || !ID(inv.TailnetID, 1024) || !validAuthority(inv.Authority) || !ID(inv.InviteID, 128) || !ID(inv.Token, 1024) || !ID(inv.Owner, 1024) || inv.ExpiresAtMs < 0 || inv.ExpiresAtMs > MaxNumber {
		return fail("BAD_REQUEST")
	}
	return nil
}
func sameIdentity(m Member, s Sender) bool {
	return m.DeviceID == s.DeviceID && m.Owner == s.Owner && m.MasterPublic == s.MasterPublic && m.ServerPublic == s.ServerPublic
}
func isAuthority(a Authority, s Sender) bool {
	return a.DeviceID == s.DeviceID && a.Owner == s.Owner && a.MasterPublic == s.MasterPublic && a.ServerPublic == s.ServerPublic
}
func validateStore(s Store) error {
	return validateMembership(s, validLegacyInvites, validLegacyReceipt)
}

func validLegacyInvites(tn *Tailnet) bool {
	for id, invite := range tn.Invites {
		if !validateInvite(id, invite, tn) {
			return false
		}
	}
	return true
}

func validLegacyReceipt(_ *Tailnet, r Receipt) bool {
	if r.Op == "invite-withdraw" {
		return false
	}
	return ValidateResult(r.Op, r.Result) == nil || (r.Op == "invite-create" && validateLegacyInviteCreateResult(r.Result) == nil)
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
			row.BoundOwner == p.BoundOwner && row.BoundSubject == p.BoundSubject && row.BoundClientPublic == p.BoundClientPublic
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

func integerParams(data []byte) error {
	d := json.NewDecoder(bytes.NewReader(data))
	d.UseNumber()
	for {
		token, err := d.Token()
		if err == io.EOF {
			return nil
		}
		if err != nil {
			return fail("BAD_REQUEST")
		}
		if n, ok := token.(json.Number); ok {
			value, err := strconv.ParseUint(string(n), 10, 64)
			if err != nil || value > MaxNumber {
				return fail("BAD_REQUEST")
			}
		}
	}
}
func DecodeFields(data []byte, v any) error { return decodeParams(data, v) }
func ValidateResult(op string, data []byte) error {
	var value any
	switch op {
	case "membership-init":
		value = &struct {
			TailnetID   string `json:"tailnetId"`
			Revision    uint64 `json:"revision"`
			Initialized bool   `json:"initialized"`
		}{}
	case "roster-fetch":
		value = &Roster{}
	case "invite-redeem":
		value = &Roster{}
	case "member-announce":
		value = &struct {
			TailnetID string `json:"tailnetId"`
			Revision  uint64 `json:"revision"`
			Member    Member `json:"member"`
		}{}
	case "member-revoke":
		value = &RevokeResult{}
	case "membership-status":
		value = &Status{}
	case admissionFetchOp:
		var result AdmissionFetchResult
		if err := decodeParams(data, &result); err != nil {
			return err
		}
		if !ID(result.TailnetID, 1024) || !ID(result.SpaceID, 1024) || !ID(result.AuthorityDeviceID, 1024) ||
			len(result.Description) == 0 || result.Description[0] != '{' {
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
	if op == "roster-fetch" || op == "invite-redeem" {
		var fields map[string]json.RawMessage
		json.Unmarshal(data, &fields)
		_, device := fields["deviceId"]
		if device != (op == "invite-redeem") {
			return fail("BAD_REQUEST")
		}
	}
	return decodeParams(data, value)
}
func IsOp(op string) bool {
	switch op {
	case "membership-init", "roster-fetch", "member-announce", "member-revoke", "membership-status", "invite-create", "invite-withdraw", "invite-redeem", "authority-repin", "tailnet-shutdown", "tailnet-forget", admissionFetchOp:
		return true
	}
	return false
}
func Parse(data []byte, remote bool) (Request, error) {
	version := ProtocolVersion
	if remote {
		version = 1
	}
	return parseVersion(data, remote, version)
}

func ParseDecisionCommand(data []byte) (Request, error) {
	return parseVersion(data, false, DecisionProtocolVersion)
}

func ValidateDecisionResult(op string, data []byte) error {
	if op == "invite-decisions" {
		var out InviteDecisionsResult
		if decodeFields(data, &out, true) != nil || !validInviteDecisionsResult(out) {
			return fail("BAD_REQUEST")
		}
		return nil
	}
	return ValidateResult(op, data)
}

func parseVersion(data []byte, remote bool, version int) (Request, error) {
	var r Request
	decisions := !remote && version == DecisionProtocolVersion
	if err := Decode(data, &r); err != nil {
		return r, err
	}
	exact := decisions || r.Op == "invite-withdraw"
	if err := requireFields(data, reflect.TypeOf(Request{}), exact); err != nil {
		return r, err
	}
	var envelope map[string]json.RawMessage
	json.Unmarshal(data, &envelope)
	if !remote && envelope["sender"] != nil {
		return r, fail("BAD_REQUEST")
	}
	if err := integerParams(r.Params); err != nil {
		return r, err
	}
	if r.V != version {
		code := "SIDECAR_PROTOCOL_MISMATCH"
		if remote {
			code = "PEER_UPGRADE_REQUIRED"
		}
		return r, fail(code)
	}
	decisionOp := decisions && r.Op == "invite-decisions"
	if (!decisionOp && !IsOp(r.Op)) || !ID(r.RequestID, 128) {
		return r, fail("BAD_REQUEST")
	}
	if remote {
		if r.Sender == nil || !validSender(*r.Sender) {
			return r, fail("BAD_REQUEST")
		}
		switch r.Op {
		case "roster-fetch", "member-announce", "member-revoke", "invite-redeem", admissionFetchOp:
		default:
			return r, fail("AUTHORITY_REQUIRED")
		}
	} else if r.Sender != nil {
		return r, fail("BAD_REQUEST")
	}
	var p any
	switch r.Op {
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
	case "invite-redeem":
		p = &RedeemParams{}
	case "authority-repin":
		p = &RepinParams{}
	case "tailnet-shutdown":
		p = &ShutdownParams{}
	case "tailnet-forget":
		p = &ForgetParams{}
	case admissionFetchOp:
		p = &AdmissionFetchParams{}
	}
	if err := decodeFields(r.Params, p, exact); err != nil {
		return r, err
	}
	if fetch, ok := p.(*AdmissionFetchParams); ok && !ID(fetch.SpaceID, 1024) {
		return r, fail("BAD_REQUEST")
	}
	if create, ok := p.(*CreateParams); ok && (!ID(create.SpaceID, 1024) || !validInviteBinding(create.BoundOwner, create.BoundSubject, create.BoundClientPublic)) {
		return r, fail("BAD_REQUEST")
	}
	if redeem, ok := p.(*RedeemParams); ok && (!ID(redeem.Invite.TailnetID, 1024) || !ID(redeem.Invite.InviteID, 128) || !ID(redeem.Invite.Token, 1024)) {
		return r, fail("BAD_REQUEST")
	}
	var fields map[string]json.RawMessage
	json.Unmarshal(r.Params, &fields)
	if exact {
		switch params := p.(type) {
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
	if r.Op == "invite-redeem" {
		_, has := fields["clientPublicByServer"]
		if has != remote {
			return r, fail("BAD_REQUEST")
		}
	}
	return r, nil
}
