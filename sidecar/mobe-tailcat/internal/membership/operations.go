package membership

import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/base64"
	"encoding/json"
	"net"
	"reflect"
	"slices"
	"sort"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/controllog"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/privatefs"
	"tailscale.com/types/key"
)

func randomToken() string {
	var b [32]byte
	if _, err := rand.Read(b[:]); err != nil {
		panic("random source unavailable")
	}
	return base64.RawURLEncoding.EncodeToString(b[:])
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
func paramsIdentity(r Request) (id, operation string) {
	var p struct {
		TailnetID   string   `json:"tailnetId"`
		OperationID string   `json:"operationId"`
		Invite      InviteV3 `json:"invite"`
	}
	json.Unmarshal(r.Params, &p)
	id = p.TailnetID
	if exchangeOp(r.Op) {
		id = p.Invite.TailnetID
	}
	return id, p.OperationID
}
func normalized(r Request, s Sender) json.RawMessage {
	var p any
	json.Unmarshal(r.Params, &p)
	return marshal(struct {
		Op     string `json:"op"`
		Params any    `json:"params"`
		Sender Sender `json:"sender"`
	}{r.Op, p, Sender{Owner: s.Owner, DeviceID: s.DeviceID, MasterPublic: s.MasterPublic, ServerPublic: s.ServerPublic}})
}
func (m *Manager) Execute(ctx context.Context, r Request) (json.RawMessage, error) {
	parsed, err := Parse(marshal(r), false)
	if err != nil {
		return nil, err
	}
	r = parsed
	switch r.Op {
	case projectOp, invalidateOp:
		return m.Project(r)
	case "replica-allow":
		var p replicaAllow
		json.Unmarshal(r.Params, &p)
		return m.allowReplica(p)
	case "replica-offer":
		return m.offerReplica(ctx, r)
	case "authority-set":
		var p AuthoritySetParams
		json.Unmarshal(r.Params, &p)
		return m.setAuthorities(p)
	case dmRosterOp:
		return m.dmRoster(ctx, r)
	case signingKeySetOp:
		return m.setSigningKey(r)
	case "signed-roster-put", "signed-roster-get":
		return m.signedRoster(r)
	case "invite-create":
		var p CreateParams
		json.Unmarshal(r.Params, &p)
		inv, err := m.Create(p)
		if err != nil {
			return nil, err
		}
		return bounded(createResult{Invite: inv})
	case "invite-decisions":
		var p DecisionsParams
		json.Unmarshal(r.Params, &p)
		return m.Decisions(p.TailnetID, p.After)
	case "invite-withdraw":
		var p WithdrawParams
		json.Unmarshal(r.Params, &p)
		out, err := m.Withdraw(p)
		if err != nil {
			return nil, err
		}
		return bounded(out)
	}
	if r.Op == "authority-repin" {
		m.mu.Lock()
		q := m.quiescent
		m.mu.Unlock()
		if q == nil || !q() {
			return nil, fail("NETWORK_NOT_QUIESCENT")
		}
	}
	m.mu.Lock()
	if m.closed || m.poisoned {
		m.mu.Unlock()
		return nil, fail("MEMBERSHIP_STORE_INVALID")
	}
	id, _ := paramsIdentity(r)
	tn := m.store.Tailnets[id]
	if tn != nil && tn.Closed {
		switch r.Op {
		case "roster-fetch", "membership-status", "tailnet-forget", "tailnet-shutdown":
		default:
			m.mu.Unlock()
			return nil, fail("MEMBER_REVOKED")
		}
	}
	if r.Op == "membership-status" {
		status, err := m.statusLocked(id)
		m.mu.Unlock()
		if err != nil {
			return nil, err
		}
		return bounded(status)
	}
	if checkOp(r.Op) && tn != nil && isAuthority(tn.Authority, m.self) {
		m.mu.Unlock()
		return nil, fail("INVITE_INVALID")
	}
	if r.Op == "membership-init" || r.Op == "authority-repin" || r.Op == "tailnet-forget" || (tn != nil && isAuthority(tn.Authority, m.self)) {
		data, err := m.localLocked(r, m.self, "", false)
		hook := m.changed
		rev := uint64(0)
		if t := m.store.Tailnets[id]; t != nil {
			rev = t.Revision
		}
		m.mu.Unlock()
		if hook != nil && (err == nil || Code(err) == "MEMBERSHIP_STORE_INVALID") {
			code := ""
			if err != nil {
				code = Code(err)
			}
			hook(id, rev, code)
		}
		return data, err
	}
	if r.Op == "invite-create" || r.Op == "invite-withdraw" || (r.Op == "tailnet-shutdown" && tn != nil && !isAuthority(tn.Authority, m.self)) {
		m.mu.Unlock()
		return nil, fail("AUTHORITY_REQUIRED")
	}
	var pin Authority
	if tn != nil {
		pin = tn.Authority
	} else if exchangeOp(r.Op) {
		var p RedeemParams
		json.Unmarshal(r.Params, &p)
		pin = p.Invite.Authority
		if !validAuthority(pin) {
			m.mu.Unlock()
			return nil, fail("INVITE_INVALID")
		}
	} else {
		m.mu.Unlock()
		return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
	}
	if r.Op == "member-revoke" {
		var p RevokeParams
		json.Unmarshal(r.Params, &p)
		if len(p.DeviceIDs) != 1 || p.DeviceIDs[0] != m.self.DeviceID {
			m.mu.Unlock()
			return nil, fail("AUTHORITY_REQUIRED")
		}
	}
	if r.Op == "member-announce" {
		r, err = m.expandLocked(r, tn)
		if err != nil {
			m.mu.Unlock()
			return nil, err
		}
	}
	if exchangeOp(r.Op) {
		var p RedeemParams
		json.Unmarshal(r.Params, &p)
		if p.Invite.Authority != pin {
			m.mu.Unlock()
			return nil, fail("AUTHORITY_PIN_MISMATCH")
		}
		if p.Invite.Version != 3 {
			m.mu.Unlock()
			return nil, fail("INVITE_VERSION_UNSUPPORTED")
		}
		if m.derive == nil {
			m.mu.Unlock()
			return nil, fail("BAD_REQUEST")
		}
		derived, e := m.derive(pin.ServerPublic)
		if e != nil {
			m.mu.Unlock()
			return nil, e
		}
		var params map[string]json.RawMessage
		json.Unmarshal(r.Params, &params)
		params["clientPublicByServer"] = marshal(map[string]string{pin.ServerPublic: derived})
		r.Params = marshal(params)
	}
	self := m.self
	var pins []Authority
	if r.Op == "roster-fetch" {
		pins = tn.pins()
	}
	m.mu.Unlock()
	start := time.Now()
	var data json.RawMessage
	if len(pins) > 1 {
		data, err = m.fetchRoster(ctx, pins, r, self)
	} else {
		data, err = m.exchange(ctx, pin, r, self)
	}
	if r.Op == previewOp {
		return data, err
	}
	if err != nil {
		m.noteFailure(id, err)
		return nil, err
	}
	if r.Op == "roster-fetch" || r.Op == "invite-redeem" || r.Op == confirmOp {
		snapshot := data
		if exchangeOp(r.Op) {
			// A replayed redemption receipt may contain an old roster. Never use
			// that receipt to renew a lease; fetch the current authority snapshot.
			start = time.Now()
			snapshot, err = m.exchange(ctx, pin, Request{V: ProtocolVersion, Op: "roster-fetch", RequestID: randomToken(), Params: marshal(FetchParams{id})}, self)
			if err != nil {
				m.noteFailure(id, err)
				return nil, err
			}
		}
		var roster Roster
		if Decode(snapshot, &roster) != nil {
			return nil, fail("BAD_REQUEST")
		}
		if roster.TailnetID != id || len(pins) < 2 && !sameAuthority(roster.Authority, pin) {
			err = fail("AUTHORITY_PIN_MISMATCH")
		}
		m.mu.Lock()
		if err == nil && m.store.Tailnets[id] == nil && (r.Op == "invite-redeem" || r.Op == confirmOp) {
			next := cloneStore(m.store)
			next.Tailnets[id] = &Tailnet{TailnetID: id, Authority: pin, Members: map[string]Member{}, Migration: Migration{Source: "new", SourceDigest: "", Completed: true}, Invites: map[string]InvitationRecord{}}
			if m.roster.Drop(id, true) != nil {
				err = fail("MEMBERSHIP_STORE_INVALID")
			} else {
				err = m.commit(next)
			}
		}
		m.mu.Unlock()
		if err == nil {
			err = m.ApplyRoster(roster, start)
		}
		if err != nil {
			m.noteFailure(id, err)
		}
	} else if r.Op == "member-announce" {
		m.queueAnnouncedRoster(id, pin, data)
	} else if r.Op == "member-revoke" {
		// The committed remote receipt closes local gates immediately, without
		// inventing a full roster at the authority's new revision.
		m.mu.Lock()
		delete(m.leases, id)
		m.keySchedule.Forget(id)
		m.codes[id] = "MEMBER_REVOKED"
		hook := m.changed
		m.mu.Unlock()
		if hook != nil {
			hook(id, 0, "MEMBER_REVOKED")
		}
	}
	return data, err
}
func (m *Manager) expandLocked(r Request, tn *Tailnet) (Request, error) {
	var p AnnounceParams
	json.Unmarshal(r.Params, &p)
	if old, ok := m.expanded[p.OperationID]; ok {
		if p.TailnetID != old.TailnetID || p.Address != old.Address || (len(p.ClientPublicByServer) > 0 && !reflect.DeepEqual(p.ClientPublicByServer, old.ClientPublicByServer)) {
			return r, fail("OPERATION_CONFLICT")
		}
		r.Params = marshal(old)
		return r, nil
	}
	if m.derive == nil {
		return r, fail("BAD_REQUEST")
	}
	generated := map[string]string{}
	for _, member := range tn.Members {
		if member.State != "active" {
			continue
		}
		d, err := m.derive(member.ServerPublic)
		if err != nil {
			return r, err
		}
		generated[member.ServerPublic] = d
	}
	if len(p.ClientPublicByServer) > 0 && !reflect.DeepEqual(p.ClientPublicByServer, generated) {
		return r, fail("MEMBER_CONFLICT")
	}
	if p.Address != m.self.Address {
		return r, fail("MEMBER_CONFLICT")
	}
	p.ClientPublicByServer = generated
	expanded := make(map[string]AnnounceParams, len(m.expanded)+1)
	for id, old := range m.expanded {
		expanded[id] = old
	}
	expanded[p.OperationID] = p
	if err := privatefs.Write(m.path+".announcements", marshal(expanded)); err != nil {
		return r, fail("MEMBERSHIP_STORE_INVALID")
	}
	m.expanded = expanded
	r.Params = marshal(p)
	return r, nil
}
func (m *Manager) localLocked(r Request, s Sender, peer string, remote bool) (json.RawMessage, error) {
	if m.closed || m.poisoned {
		return nil, fail("MEMBERSHIP_STORE_INVALID")
	}
	id, operation := paramsIdentity(r)
	tn := m.store.Tailnets[id]
	if remote {
		if tn == nil {
			return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
		}
		if !isAuthority(tn.Authority, m.self) {
			return nil, fail("AUTHORITY_REQUIRED")
		}
		if r.Op == "member-announce" {
			var p AnnounceParams
			json.Unmarshal(r.Params, &p)
			if p.ClientPublicByServer[m.self.ServerPublic] != peer || peer == "" {
				return nil, fail("MEMBER_CONFLICT")
			}
		}
		if r.Op == "member-revoke" && operation != "" {
			if receipt, ok := m.store.Operations[operation]; ok {
				if string(receipt.Request) != string(normalized(r, s)) {
					return nil, fail("OPERATION_CONFLICT")
				}
				return receipt.Result, nil
			}
		}
		if r.Op != "invite-redeem" && !(tn.Closed && r.Op == "roster-fetch") {
			row, ok := tn.Members[s.DeviceID]
			if !ok {
				return nil, fail("MEMBER_UNKNOWN")
			}
			if row.State != "active" {
				return nil, fail("MEMBER_REVOKED")
			}
			if !sameIdentity(row, s) || !m.fromOwnDevice(tn, row, peer) {
				return nil, fail("MEMBER_CONFLICT")
			}
			if r.Op == dmRosterOp || r.Op == memberSigningKeyOp {
				if tn.Closed || s.DeviceID == m.self.DeviceID {
					return nil, fail("AUTHORITY_REQUIRED")
				}
				if peer == "" || row.ClientPublicByServer[m.self.ServerPublic] != peer {
					return nil, fail("MEMBER_CONFLICT")
				}
				if !m.valid(tn, time.Now()) {
					return nil, fail("AUTHORITY_REQUIRED")
				}
				return nil, nil
			}
		}
		if r.Op == "member-revoke" {
			var p RevokeParams
			json.Unmarshal(r.Params, &p)
			if len(p.DeviceIDs) != 1 || p.DeviceIDs[0] != s.DeviceID {
				return nil, fail("AUTHORITY_REQUIRED")
			}
		}
	}
	if exchangeOp(r.Op) {
		var p RedeemParams
		json.Unmarshal(r.Params, &p)
		if p.Invite.Version != 3 {
			return nil, fail("INVITE_VERSION_UNSUPPORTED")
		}
		return nil, fail("MEMBER_CONFLICT")
	}
	normal := normalized(r, s)
	if operation != "" {
		if receipt, ok := m.store.Operations[operation]; ok {
			if string(receipt.Request) != string(normal) {
				return nil, fail("OPERATION_CONFLICT")
			}
			return receipt.Result, nil
		}
	}
	if tn != nil && tn.Closed {
		switch r.Op {
		case "roster-fetch", "tailnet-forget", "tailnet-shutdown":
		default:
			return nil, fail("MEMBER_REVOKED")
		}
	}
	next := cloneStore(m.store)
	current := next.Tailnets[id]
	var result any
	var err error
	switch r.Op {
	case "membership-init":
		var p InitParams
		json.Unmarshal(r.Params, &p)
		if tn != nil {
			return nil, fail("MEMBERSHIP_ALREADY_INITIALIZED")
		}
		if !validAuthority(p.Authority) || !p.Migration.Completed || (p.Migration.Source != "new" && p.Migration.Source != "directory-0.5.5") {
			return nil, fail("BAD_REQUEST")
		}
		current = &Tailnet{TailnetID: id, Authority: p.Authority, Members: map[string]Member{}, Migration: p.Migration, Invites: map[string]InvitationRecord{}}
		if isAuthority(p.Authority, m.self) {
			current.Revision = 1
			for _, member := range p.Members {
				if member.State != "active" {
					return nil, fail("BAD_REQUEST")
				}
				if _, ok := current.Members[member.DeviceID]; ok {
					return nil, fail("MEMBER_CONFLICT")
				}
				member.Revision = 1
				member.ClientPublicByServer = map[string]string{}
				current.Members[member.DeviceID] = member
			}
		} else if len(p.Members) > 0 {
			return nil, fail("AUTHORITY_REQUIRED")
		}
		next.Tailnets[id] = current
		result = map[string]any{"tailnetId": id, "revision": current.Revision, "initialized": true}
	case "roster-fetch":
		if current == nil {
			return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
		}
		return bounded(roster(current))
	case "member-announce":
		if current == nil {
			return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
		}
		if !remote {
			r, err = m.expandLocked(r, current)
			if err != nil {
				return nil, err
			}
		}
		var p AnnounceParams
		json.Unmarshal(r.Params, &p)
		row, ok := current.Members[s.DeviceID]
		if !ok {
			return nil, fail("MEMBER_UNKNOWN")
		}
		if row.State != "active" {
			return nil, fail("MEMBER_REVOKED")
		}
		if !sameIdentity(row, s) || !address(p.Address, row.ServerPublic, false) {
			return nil, fail("MEMBER_CONFLICT")
		}
		if remote && p.ClientPublicByServer[m.self.ServerPublic] != peer {
			return nil, fail("MEMBER_CONFLICT")
		}
		if row.Address != p.Address || !reflect.DeepEqual(row.ClientPublicByServer, p.ClientPublicByServer) {
			current.Revision++
			row.Revision = current.Revision
			row.Address = p.Address
			row.ClientPublicByServer = p.ClientPublicByServer
			current.Members[s.DeviceID] = row
		}
		result = map[string]any{"tailnetId": id, "revision": current.Revision, "member": row}
	case "member-revoke":
		var p RevokeParams
		json.Unmarshal(r.Params, &p)
		if current == nil {
			return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
		}
		if !p.Confirmed {
			return nil, fail("CONFIRMATION_REQUIRED")
		}
		if p.ExpectedRevision != current.Revision {
			return nil, fail("REVISION_CONFLICT")
		}
		if len(p.DeviceIDs) == 0 || !ID(p.Reason, 1024) {
			return nil, fail("BAD_REQUEST")
		}
		seen := map[string]bool{}
		for _, device := range p.DeviceIDs {
			if seen[device] {
				return nil, fail("BAD_REQUEST")
			}
			seen[device] = true
			if _, ok := current.Members[device]; !ok {
				return nil, fail("MEMBER_UNKNOWN")
			}
			if slices.Contains(current.authorityIDs(), device) {
				if len(current.authorityIDs()) > 1 {
					return nil, fail("AUTHORITY_REQUIRED")
				}
				return nil, fail("LAST_AUTHORITY_REFUSED")
			}
			if device == m.self.DeviceID {
				return nil, fail("SELF_REVOKE_REFUSED")
			}
		}
		backup, err := m.backup()
		if err != nil {
			return nil, err
		}
		withdrawApprovalsForLastDevices(current, p.DeviceIDs)
		current.Revision++
		for _, device := range p.DeviceIDs {
			row := current.Members[device]
			row.State = "tombstone"
			row.Revision = current.Revision
			row.Address = ""
			row.ClientPublicByServer = map[string]string{}
			current.Members[device] = row
		}
		sort.Strings(p.DeviceIDs)
		result = RevokeResult{id, current.Revision, p.DeviceIDs, backup, "lease-bounded"}
	case "invite-redeem":
		return nil, fail("MEMBER_CONFLICT")
	case "authority-repin":
		var p RepinParams
		json.Unmarshal(r.Params, &p)
		if current == nil {
			return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
		}
		if !p.Confirmed {
			return nil, fail("CONFIRMATION_REQUIRED")
		}
		if p.ExpectedRevision != current.Revision {
			return nil, fail("REVISION_CONFLICT")
		}
		if !validAuthority(p.Authority) {
			return nil, fail("BAD_REQUEST")
		}
		row, ok := current.Members[p.Authority.DeviceID]
		if !ok || row.State != "active" || !isAuthority(p.Authority, Sender{row.Owner, row.DeviceID, row.MasterPublic, row.ServerPublic, row.Address}) {
			return nil, fail("MEMBER_UNKNOWN")
		}
		backup, err := m.backup()
		if err != nil {
			return nil, err
		}
		current.Authority = p.Authority
		current.AuthorityDeviceIDs = nil
		result = map[string]any{"tailnetId": id, "revision": current.Revision, "backupPath": backup, "restartRequired": true}
	case "tailnet-shutdown":
		var p ShutdownParams
		json.Unmarshal(r.Params, &p)
		if current == nil {
			return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
		}
		if remote || !isAuthority(current.Authority, m.self) {
			return nil, fail("AUTHORITY_REQUIRED")
		}
		if !p.Confirmed {
			return nil, fail("CONFIRMATION_REQUIRED")
		}
		if p.ExpectedRevision != current.Revision {
			return nil, fail("REVISION_CONFLICT")
		}
		if !ID(p.Reason, 1024) {
			return nil, fail("BAD_REQUEST")
		}
		backup, err := m.backup()
		if err != nil {
			return nil, err
		}
		closedAt := time.Now().UnixMilli()
		current.Revision++
		current.Closed = true
		current.ClosedAtMs = closedAt
		for device, member := range current.Members {
			member.State = "tombstone"
			member.Revision = current.Revision
			member.Address = ""
			member.ClientPublicByServer = map[string]string{}
			current.Members[device] = member
		}
		for inviteID, invite := range current.Invites {
			invite.Projection.Active = false
			invite.State = InviteStateWithdrawn
			current.Invites[inviteID] = invite
		}
		result = map[string]any{"tailnetId": id, "revision": current.Revision, "closed": true,
			"closedAtMs": closedAt, "backupPath": backup, "propagation": "lease-bounded"}
	case "tailnet-forget":
		var p ForgetParams
		json.Unmarshal(r.Params, &p)
		if current == nil {
			return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
		}
		if !current.Closed && isAuthority(current.Authority, m.self) {
			return nil, fail("LAST_AUTHORITY_REFUSED")
		}
		if !current.Closed && !p.OrgDeleted && !p.Left {
			return nil, fail("CONFIRMATION_REQUIRED")
		}
		delete(next.Tailnets, id)
		for operationID, receipt := range next.Operations {
			if receipt.TailnetID == id {
				delete(next.Operations, operationID)
			}
		}
		result = map[string]any{"tailnetId": id, "forgotten": true}
	default:
		return nil, fail("BAD_REQUEST")
	}
	data, err := bounded(result)
	if err != nil {
		return nil, err
	}
	// Every resulting roster must fit one control frame, not only this receipt.
	if current != nil && r.Op != "tailnet-forget" {
		if _, err := bounded(roster(current)); err != nil {
			return nil, err
		}
	}
	if r.Op != "tailnet-forget" {
		next.Operations[operation] = Receipt{operation, r.Op, id, normal, data}
	}
	if r.Op == "membership-init" || r.Op == "authority-repin" || r.Op == "tailnet-forget" {
		if err := m.validate(next); err != nil {
			return nil, err
		}
		if r.Op == "authority-repin" && m.roster.Release(id) != nil || r.Op != "authority-repin" && m.roster.Drop(id, r.Op == "membership-init") != nil {
			return nil, fail("MEMBERSHIP_STORE_INVALID")
		}
	}
	if err := m.commit(next); err != nil {
		return nil, err
	}
	if r.Op == "authority-repin" || r.Op == "tailnet-shutdown" {
		delete(m.leases, id)
		m.suspended[id] = true
	}
	if r.Op == "tailnet-forget" {
		delete(m.pendingRosters, id)
		m.keySchedule.Forget(id)
		delete(m.leases, id)
		delete(m.suspended, id)
		delete(m.codes, id)
		delete(m.retries, id)
		for operationID, announced := range m.expanded {
			if announced.TailnetID == id {
				delete(m.expanded, operationID)
			}
		}
	}
	return data, nil
}

func (p CreateParams) validGrant(nowMs int64) bool {
	return ID(p.SpaceID, 1024) && p.ExpiresAtMs > nowMs && p.ExpiresAtMs <= nowMs+3_600_000 &&
		validInviteBinding(p.BoundOwner, p.BoundSubject, p.BoundClientPublic, p.ExistingMember)
}

func (p CreateParams) newInvite() Invite {
	return Invite{
		InviteID: randomToken(), Token: randomToken(), SpaceID: p.SpaceID,
		BoundOwner: p.BoundOwner, BoundSubject: p.BoundSubject, BoundClientPublic: p.BoundClientPublic,
		ExpiresAtMs: p.ExpiresAtMs, State: InviteStateIssued,
	}
}

func (rows InvitationRecords) Create(p CreateParams, nowMs int64) (InvitationRecord, error) {
	if !ID(p.OperationID, 128) || !ID(p.TailnetID, 1024) || !p.validGrant(nowMs) || p.ExpiresAtMs <= 0 || p.ExpiresAtMs > MaxNumber {
		return InvitationRecord{}, fail("BAD_REQUEST")
	}
	if rows == nil {
		return InvitationRecord{}, fail("MEMBERSHIP_STORE_INVALID")
	}
	for _, existing := range rows {
		if existing.Generation != p.OperationID {
			continue
		}
		if existing.State == InviteStateWithdrawn {
			return InvitationRecord{}, fail("INVITE_WITHDRAWN")
		}
		return InvitationRecord{}, fail("OPERATION_CONFLICT")
	}
	record := InvitationRecord{Invite: p.newInvite(), Generation: p.OperationID, ExistingMember: p.ExistingMember}
	if _, exists := rows[record.InviteID]; exists {
		return InvitationRecord{}, fail("OPERATION_CONFLICT")
	}
	rows[record.InviteID] = record
	return record, nil
}

func (rows InvitationRecords) CheckCreateReplay(generation string, invite InviteV3) error {
	record, ok := rows[invite.InviteID]
	if !ok || record.Generation != generation || record.State == InviteStateWithdrawn {
		return fail("INVITE_WITHDRAWN")
	}
	if invite.Version != 3 || record.Token != invite.Token || record.ExpiresAtMs != invite.ExpiresAtMs {
		return fail("MEMBERSHIP_STORE_INVALID")
	}
	_, err := record.decision(invite.TailnetID, invite.InviteID)
	return err
}

func (rows InvitationRecords) Withdraw(tailnetID, inviteID, generation string) (WithdrawResult, error) {
	if !ID(tailnetID, 1024) || !ID(inviteID, 128) || !ID(generation, 128) {
		return WithdrawResult{}, fail("BAD_REQUEST")
	}
	record, ok := rows[inviteID]
	if !ok {
		return WithdrawResult{}, fail("INVITE_INVALID")
	}
	if record.Generation != generation {
		return WithdrawResult{}, fail("INVITE_GENERATION_MISMATCH")
	}
	if _, err := record.decision(tailnetID, inviteID); err != nil {
		return WithdrawResult{}, err
	}
	record.Projection.Active = false
	record.State = InviteStateWithdrawn
	rows[inviteID] = record
	return record.withdrawResult(tailnetID), nil
}

func (record InvitationRecord) withdrawResult(tailnetID string) WithdrawResult {
	return WithdrawResult{
		TailnetID: tailnetID, SpaceID: record.SpaceID, InviteID: record.InviteID, Generation: record.Generation,
		State: record.State, Withdrawn: true, Consumed: record.DeviceID != "",
		Owner: record.Owner, DeviceID: record.DeviceID, Peer: record.Peer,
		MasterPublic: record.MasterPublic, ServerPublic: record.ServerPublic,
	}
}

func (m *DecisionStore) authorityLocked(id string) (*storedTailnet[InvitationRecord], error) {
	if m.closed || m.poisoned {
		return nil, fail("MEMBERSHIP_STORE_INVALID")
	}
	tn := m.store.Tailnets[id]
	if tn == nil || !isAuthority(tn.Authority, m.self) {
		return nil, fail("AUTHORITY_REQUIRED")
	}
	if tn.Closed {
		return nil, fail("MEMBER_REVOKED")
	}
	return tn, nil
}

func (m *DecisionStore) Decisions(tailnetID, after string) (json.RawMessage, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	tn, err := m.authorityLocked(tailnetID)
	if err != nil {
		return nil, err
	}
	return InvitationRecords(tn.Invites).Decisions(tailnetID, after, time.Now().UnixMilli())
}

func (m *DecisionStore) prepareLocked(op, id, operation string, params any) (Receipt, error) {
	if !ID(id, 1024) || !ID(operation, 128) {
		return Receipt{}, fail("BAD_REQUEST")
	}
	if _, err := m.authorityLocked(id); err != nil {
		return Receipt{}, err
	}
	return m.invitationReceiptLocked(op, id, operation, marshal(params), m.self)
}

func (m *DecisionStore) invitationReceiptLocked(op, id, operation string, params json.RawMessage, sender Sender) (Receipt, error) {
	normal := normalized(Request{Op: op, Params: params}, sender)
	prior, ok := m.store.Operations[operation]
	if !ok {
		return Receipt{OperationID: operation, Op: op, TailnetID: id, Request: normal}, nil
	}
	if prior.Op != op || prior.TailnetID != id {
		return Receipt{}, fail("OPERATION_CONFLICT")
	}
	var saved invitationRequest
	if err := decodeParams(prior.Request, &saved); err != nil {
		return Receipt{}, fail("MEMBERSHIP_STORE_INVALID")
	}
	if string(normalized(Request{Op: saved.Op, Params: saved.Params}, saved.Sender)) != string(normal) {
		return Receipt{}, fail("OPERATION_CONFLICT")
	}
	return prior, nil
}

func (m *DecisionStore) commitInvitationLocked(next membershipStore[InvitationRecord], r Receipt, result any) error {
	data, err := bounded(result)
	if err != nil {
		return err
	}
	r.Result = data
	next.Operations[r.OperationID] = r
	return m.commit(next)
}

func (m *DecisionStore) admissionLocked(p RedeemParams, s Sender, peer string) (InvitationRecord, error) {
	inv := p.Invite
	tn, err := m.authorityLocked(inv.TailnetID)
	if err != nil {
		return InvitationRecord{}, err
	}
	if inv.Version != 3 {
		return InvitationRecord{}, fail("INVITE_VERSION_UNSUPPORTED")
	}
	row, ok := tn.Invites[inv.InviteID]
	if !ok || inv.Authority != tn.Authority || inv.ExpiresAtMs != row.ExpiresAtMs ||
		subtle.ConstantTimeCompare([]byte(inv.Token), []byte(row.Token)) != 1 ||
		(row.State == InviteStateWithdrawn && (row.BoundOwner == "" || row.DeviceID != "")) {
		return InvitationRecord{}, fail("INVITE_INVALID")
	}
	if !address(s.Address, s.ServerPublic, false) || len(p.ClientPublicByServer) != 1 || !validPeerBinding(p.ClientPublicByServer, m.self.ServerPublic, peer, s) {
		return InvitationRecord{}, fail("MEMBER_CONFLICT")
	}
	if row.BoundOwner != "" && (row.BoundOwner != s.Owner || row.BoundClientPublic != peer) {
		return InvitationRecord{}, fail("INVITE_INVALID")
	}
	if row.State == InviteStateWithdrawn {
		return InvitationRecord{}, fail("INVITE_WITHDRAWN")
	}
	if row.expired(time.Now().UnixMilli()) {
		return InvitationRecord{}, fail("INVITE_EXPIRED")
	}
	return row, nil
}

func (m *DecisionStore) redeem(conn net.Conn, r Request, peer string, server key.NodePrivate, derive Derive, deadline time.Time) (json.RawMessage, error) {
	var p RedeemParams
	if json.Unmarshal(r.Params, &p) != nil || r.Sender == nil {
		return nil, fail("BAD_REQUEST")
	}
	s := *r.Sender
	m.mu.Lock()
	issued, err := m.admissionLocked(p, s, peer)
	m.mu.Unlock()
	if err != nil {
		return nil, err
	}
	if server.IsZero() || server.Public().String() != p.Invite.Authority.ServerPublic {
		return nil, fail("INVITE_INVALID")
	}
	var nonce [32]byte
	if _, err := rand.Read(nonce[:]); err != nil {
		return nil, fail("INTERNAL")
	}
	challenge := challengeData{ProofKey: proofKey(issued.Invite), SpaceID: issued.SpaceID, Generation: issued.Generation, Nonce: base64.RawURLEncoding.EncodeToString(nonce[:])}
	if json.NewEncoder(conn).Encode(Response{V: PeerVersion, Event: "invite-challenge", RequestID: r.RequestID, Op: r.Op, Data: marshal(challenge)}) != nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	frame, _, err := readControlFrame(conn)
	if err != nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	c := proofContext(p, peer, s.MasterPublic, issued.SpaceID, issued.Generation, nonce)
	if err := verifyRedemption(frame, r.RequestID, server, issued.BoundClientPublic, c); err != nil {
		return nil, err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if !time.Now().Before(deadline) {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	row, err := m.admissionLocked(p, s, peer)
	if err != nil {
		return nil, err
	}
	if row.Generation != issued.Generation || row.SpaceID != issued.SpaceID || row.BoundOwner != issued.BoundOwner ||
		row.BoundSubject != issued.BoundSubject || row.BoundClientPublic != issued.BoundClientPublic ||
		row.ExistingMember != issued.ExistingMember {
		return nil, fail("INVITE_INVALID")
	}
	return m.consumeLocked(row, p, s, peer, derive)
}

func (m *DecisionStore) consumeLocked(row InvitationRecord, p RedeemParams, s Sender, peer string, derive Derive) (json.RawMessage, error) {
	id := p.Invite.TailnetID
	tn := m.store.Tailnets[id]
	if row.State == InviteStateRedeemed {
		if row.Peer != peer {
			return nil, fail("INVITE_CONSUMED")
		}
		if !sameInviteClaim(row.Invite, s) {
			return nil, fail("MEMBER_CONFLICT")
		}
		member := tn.Members[s.DeviceID]
		if member.State != "active" {
			return nil, fail("MEMBER_REVOKED")
		}
		if !sameIdentity(member, s) || member.ClientPublicByServer[m.self.ServerPublic] != peer {
			return nil, fail("MEMBER_CONFLICT")
		}
	}
	op, params := "invite-redeem", marshal(p)
	if row.Confirmed != nil {
		if row.State == InviteStateRedeemed {
			return nil, fail("INVITE_CONSUMED")
		}
		op, params = confirmOp, marshal(confirmationReceipt{row.InviteID, row.Generation, p.OperationID, peer, *row.Confirmed})
	}
	receipt, err := m.invitationReceiptLocked(op, id, p.OperationID, params, s)
	if err != nil {
		return nil, err
	}
	if row.State == InviteStateRedeemed {
		if receipt.Result == nil {
			return nil, fail("INVITE_CONSUMED")
		}
		return receipt.Result, nil
	}
	if receipt.Result != nil {
		return nil, fail("OPERATION_CONFLICT")
	}
	if err := checkInviteAdmitPreconditions(m.store, tn, row, s, peer, m.self.ServerPublic, p.ClientPublicByServer, derive != nil); err != nil {
		return nil, err
	}
	if inviteClaimsConflict(tn, row, s) {
		return nil, fail("MEMBER_CONFLICT")
	}
	next := cloneStore(m.store)
	current := next.Tailnets[id]
	if row.SpaceID == id {
		if err := current.addRootMember(m.self.DeviceID, s, p.ClientPublicByServer, derive); err != nil {
			return nil, err
		}
	}
	row.State, row.Owner, row.DeviceID, row.Peer = InviteStateRedeemed, s.Owner, s.DeviceID, peer
	row.MasterPublic, row.ServerPublic = s.MasterPublic, s.ServerPublic
	current.Invites[row.InviteID] = row
	out := roster(current)
	out.DeviceID = s.DeviceID
	if row.Confirmed != nil && time.Now().UnixMilli() >= row.Confirmed.ExpiresAtMs {
		return nil, fail("INVITE_INVALID")
	}
	if err := m.commitInvitationLocked(next, receipt, out); err != nil {
		return nil, err
	}
	return m.store.Operations[p.OperationID].Result, nil
}

func (m *DecisionStore) Create(p CreateParams) (InviteV3, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	r, err := m.prepareLocked("invite-create", p.TailnetID, p.OperationID, p)
	if err != nil {
		return InviteV3{}, err
	}
	if r.Result != nil {
		var out createResult
		if err := decodeParams(r.Result, &out); err != nil {
			return InviteV3{}, fail("MEMBERSHIP_STORE_INVALID")
		}
		rows := InvitationRecords(m.store.Tailnets[p.TailnetID].Invites)
		if err := rows.CheckCreateReplay(p.OperationID, out.Invite); err != nil {
			return InviteV3{}, err
		}
		return out.Invite, nil
	}
	next := cloneStore(m.store)
	tn := next.Tailnets[p.TailnetID]
	record, err := InvitationRecords(tn.Invites).Create(p, time.Now().UnixMilli())
	if err != nil {
		return InviteV3{}, err
	}
	inv := InviteV3{3, p.TailnetID, tn.Authority, record.InviteID, record.Token, record.ExpiresAtMs}
	if err := m.commitInvitationLocked(next, r, createResult{Invite: inv}); err != nil {
		return InviteV3{}, err
	}
	return inv, nil
}

func (m *DecisionStore) Withdraw(p WithdrawParams) (WithdrawResult, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	r, err := m.prepareLocked("invite-withdraw", p.TailnetID, p.OperationID, p)
	if err != nil {
		return WithdrawResult{}, err
	}
	if r.Result != nil {
		var out WithdrawResult
		if err := decodeParams(r.Result, &out); err != nil {
			return WithdrawResult{}, fail("MEMBERSHIP_STORE_INVALID")
		}
		return out, nil
	}
	next := cloneStore(m.store)
	rows := InvitationRecords(next.Tailnets[p.TailnetID].Invites)
	out, err := rows.Withdraw(p.TailnetID, p.InviteID, p.Generation)
	if err != nil {
		return WithdrawResult{}, err
	}
	if err := m.commitInvitationLocked(next, r, out); err != nil {
		return WithdrawResult{}, err
	}
	return out, nil
}
