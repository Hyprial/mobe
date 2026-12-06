// The authority announces its derived key in the redemption roster so it can
// reach the joining device before the next periodic refresh.
package membership

import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/base64"
	"encoding/json"
	"reflect"
	"sort"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/privatefs"
)

func randomToken() string {
	var b [32]byte
	if _, err := rand.Read(b[:]); err != nil {
		panic("random source unavailable")
	}
	return base64.RawURLEncoding.EncodeToString(b[:])
}
func paramsIdentity(r Request) (id, operation string) {
	var p struct {
		TailnetID   string   `json:"tailnetId"`
		OperationID string   `json:"operationId"`
		Invite      InviteV2 `json:"invite"`
	}
	json.Unmarshal(r.Params, &p)
	id = p.TailnetID
	if r.Op == "invite-redeem" {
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
	id, operation := paramsIdentity(r)
	if r.Op == localDetachOp {
		if err := m.consumeLocalDetach(detachFilename(id), operation); err != nil {
			return nil, err
		}
		return json.RawMessage(`{}`), nil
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
	if r.Op == "membership-init" || r.Op == "invite-redeem" {
		intent, err := m.readLocalDetach(detachFilename(id))
		if err != nil || intent != nil {
			m.mu.Unlock()
			if err != nil {
				return nil, err
			}
			return nil, fail("CONFIRMATION_REQUIRED")
		}
	}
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
	if r.Op == "org-leave-notice" || r.Op == admissionFetchOp {
		if tn == nil {
			m.mu.Unlock()
			return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
		}
		if isAuthority(tn.Authority, m.self) {
			m.mu.Unlock()
			return nil, fail("AUTHORITY_REQUIRED")
		}
		if !m.valid(tn, time.Now()) {
			m.mu.Unlock()
			return nil, fail("MEMBER_REVOKED")
		}
		pin, self := tn.Authority, m.self
		m.mu.Unlock()
		if r.Op == admissionFetchOp {
			return m.fetchAdmissionDescription(ctx, pin, r, self)
		}
		return m.sendLeaveNotice(ctx, pin, r, self)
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
	if r.Op == "invite-create" || (r.Op == "tailnet-shutdown" && tn != nil && !isAuthority(tn.Authority, m.self)) {
		m.mu.Unlock()
		return nil, fail("AUTHORITY_REQUIRED")
	}
	var pin Authority
	if tn != nil {
		pin = tn.Authority
	} else if r.Op == "invite-redeem" {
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
	uidRedeem := false
	if r.Op == "invite-redeem" {
		var p RedeemParams
		json.Unmarshal(r.Params, &p)
		uidRedeem = p.Invite.OrgBinding != nil
		if p.Invite.Authority != pin {
			m.mu.Unlock()
			return nil, fail("AUTHORITY_PIN_MISMATCH")
		}
		if p.Invite.Version != 2 {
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
		p.ClientPublicByServer = map[string]string{pin.ServerPublic: derived}
		r.Params = marshal(p)
	}
	self := m.self
	generation := m.detachGeneration[id]
	m.mu.Unlock()
	start := time.Now()
	data, err := m.exchange(ctx, pin, r, self)
	if err != nil {
		m.noteFailure(id, generation, Code(err))
		return nil, err
	}
	if uidRedeem {
		var receipt Roster
		if Decode(data, &receipt) != nil || receipt.TailnetID != id || receipt.DeviceID != self.DeviceID || receipt.Authority != pin || receipt.Closed {
			return nil, fail("AUTHORITY_PIN_MISMATCH")
		}
	}
	if r.Op == "roster-fetch" || r.Op == "invite-redeem" {
		snapshot := data
		if r.Op == "invite-redeem" {
			// A replayed redemption receipt may contain an old roster. Never use
			// that receipt to renew a lease; fetch the current authority snapshot.
			start = time.Now()
			snapshot, err = m.exchange(ctx, pin, Request{V: ProtocolVersion, Op: "roster-fetch", RequestID: randomToken(), Params: marshal(FetchParams{id})}, self)
			if err != nil {
				m.noteFailure(id, generation, Code(err))
				return nil, err
			}
		}
		var roster Roster
		if Decode(snapshot, &roster) != nil || roster.TailnetID != id {
			return nil, fail("BAD_REQUEST")
		}
		m.mu.Lock()
		if m.detachGeneration[id] != generation {
			m.mu.Unlock()
			return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
		}
		if m.closed || m.poisoned {
			m.mu.Unlock()
			return nil, fail("MEMBERSHIP_STORE_INVALID")
		}
		if m.store.Tailnets[id] == nil && r.Op == "invite-redeem" {
			intent, readErr := m.readLocalDetach(detachFilename(id))
			if readErr != nil || intent != nil {
				m.mu.Unlock()
				if readErr != nil {
					return nil, readErr
				}
				return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
			}
			if !uidRedeem {
				next := cloneStore(m.store)
				next.Tailnets[id] = newPinnedTailnet(id, pin)
				err = m.commit(next)
			}
		}
		if uidRedeem {
			err = m.applyUIDRosterLocked(roster, start, pin, self)
		} else if err == nil {
			err = m.applyRosterLocked(roster, start)
		}
		hook := m.changed
		m.mu.Unlock()
		if err != nil {
			m.noteFailure(id, generation, Code(err))
		} else if hook != nil {
			hook(id, roster.Revision, "")
		}
	} else if r.Op == "member-revoke" {
		// The committed remote receipt closes local gates immediately, without
		// inventing a full roster at the authority's new revision.
		m.mu.Lock()
		if m.detachGeneration[id] != generation {
			m.mu.Unlock()
			return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
		}
		delete(m.leases, id)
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
			if !sameIdentity(row, s) {
				return nil, fail("MEMBER_CONFLICT")
			}
			if r.Op == "org-leave-notice" || r.Op == admissionFetchOp {
				if tn.Closed || s.DeviceID == m.self.DeviceID {
					return nil, fail("AUTHORITY_REQUIRED")
				}
				if peer == "" || row.ClientPublicByServer[m.self.ServerPublic] != peer {
					return nil, fail("MEMBER_CONFLICT")
				}
				if r.Op == admissionFetchOp && !m.valid(tn, time.Now()) {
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
	if r.Op == "invite-redeem" {
		var p RedeemParams
		json.Unmarshal(r.Params, &p)
		if p.IDToken != "" || p.Invite.OrgBinding != nil {
			return nil, fail("INVITE_INVALID")
		}
		if tn != nil {
			invite := tn.Invites[p.Invite.InviteID]
			if invite.OrgBinding != nil {
				return nil, fail("INVITE_INVALID")
			}
			if invite.State == "redeemed" && invite.DeviceID == s.DeviceID && tn.Members[s.DeviceID].State == "tombstone" {
				return nil, fail("MEMBER_REVOKED")
			}
		}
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
		current = &Tailnet{TailnetID: id, Authority: p.Authority, Members: map[string]Member{}, Migration: p.Migration, Invites: map[string]Invite{}}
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
			if device == current.Authority.DeviceID {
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
	case "invite-create":
		if remote || current == nil || !isAuthority(current.Authority, m.self) {
			return nil, fail("AUTHORITY_REQUIRED")
		}
		var p CreateParams
		json.Unmarshal(r.Params, &p)
		now := time.Now().UnixMilli()
		if !ID(p.Owner, 1024) || p.ExpiresAtMs <= now || p.ExpiresAtMs > now+3600000 {
			return nil, fail("BAD_REQUEST")
		}
		invite := Invite{InviteID: randomToken(), Token: randomToken(), Owner: p.Owner, ExpiresAtMs: p.ExpiresAtMs, State: "issued", OrgBinding: p.OrgBinding}
		link := InviteV2{Version: 2, TailnetID: id, Authority: current.Authority, InviteID: invite.InviteID,
			Token: invite.Token, Owner: invite.Owner, ExpiresAtMs: invite.ExpiresAtMs, OrgBinding: p.OrgBinding}
		if p.OrgBinding != nil {
			pin := current.Authority
			invite.Authority = &pin
			link.AuthorityKeyFingerprint = serverKeyFingerprint(pin.ServerPublic)
		}
		current.Invites[invite.InviteID] = invite
		result = map[string]any{"invite": link}
	case "invite-redeem":
		var p RedeemParams
		json.Unmarshal(r.Params, &p)
		if current == nil {
			return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
		}
		if p.Invite.Version != 2 {
			return nil, fail("INVITE_VERSION_UNSUPPORTED")
		}
		invite, ok := current.Invites[p.Invite.InviteID]
		if !ok || p.Invite.Authority != current.Authority || p.Invite.Token != invite.Token || p.Invite.Owner != invite.Owner || p.Invite.ExpiresAtMs != invite.ExpiresAtMs || s.Owner != invite.Owner || invite.State == "revoked" {
			return nil, fail("INVITE_INVALID")
		}
		if invite.State == "redeemed" {
			if invite.DeviceID != s.DeviceID {
				return nil, fail("INVITE_CONSUMED")
			}
			row := current.Members[s.DeviceID]
			if row.State != "active" {
				return nil, fail("MEMBER_REVOKED")
			}
			if !sameIdentity(row, s) {
				return nil, fail("MEMBER_CONFLICT")
			}
			rr := roster(current)
			rr.DeviceID = s.DeviceID
			result = rr
			for _, receipt := range next.Operations {
				if receipt.Op != "invite-redeem" {
					continue
				}
				var prior struct {
					Params RedeemParams `json:"params"`
					Sender Sender       `json:"sender"`
				}
				json.Unmarshal(receipt.Request, &prior)
				if prior.Params.Invite.InviteID == invite.InviteID && prior.Sender.DeviceID == s.DeviceID {
					var original Roster
					json.Unmarshal(receipt.Result, &original)
					result = original
					break
				}
			}
			break
		}
		if time.Now().UnixMilli() >= invite.ExpiresAtMs {
			return nil, fail("INVITE_EXPIRED")
		}
		if !validSender(s) || !address(s.Address, s.ServerPublic, false) || p.ClientPublicByServer[m.self.ServerPublic] != peer || peer == "" {
			return nil, fail("MEMBER_CONFLICT")
		}
		if old, ok := current.Members[s.DeviceID]; ok && !sameIdentity(old, s) {
			return nil, fail("MEMBER_CONFLICT")
		}
		rr, err := m.recordRedeemedDevice(current, invite, s, p.ClientPublicByServer)
		if err != nil {
			return nil, err
		}
		result = rr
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
			invite.State = "revoked"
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
		if !current.Closed && !p.OrgDeleted {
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
	if err := m.commit(next); err != nil {
		return nil, err
	}
	if r.Op == "authority-repin" || r.Op == "tailnet-shutdown" {
		delete(m.leases, id)
		m.suspended[id] = true
	}
	if r.Op == "tailnet-forget" {
		delete(m.leases, id)
		delete(m.suspended, id)
		delete(m.codes, id)
		for operationID, announced := range m.expanded {
			if announced.TailnetID == id {
				delete(m.expanded, operationID)
			}
		}
	}
	return data, nil
}
func (m *Manager) recordRedeemedDevice(tn *Tailnet, invite Invite, sender Sender, derivedKeys map[string]string) (Roster, error) {
	if m.derive == nil {
		return Roster{}, fail("BAD_REQUEST")
	}
	derived, err := m.derive(sender.ServerPublic)
	if err != nil {
		return Roster{}, err
	}
	tn.Revision++
	local := tn.Members[m.self.DeviceID]
	local.ClientPublicByServer[sender.ServerPublic] = derived
	local.Revision = tn.Revision
	tn.Members[m.self.DeviceID] = local
	tn.Members[sender.DeviceID] = Member{sender.Owner, sender.DeviceID, sender.MasterPublic, sender.ServerPublic, derivedKeys, sender.Address, "active", tn.Revision}
	invite.State = "redeemed"
	invite.DeviceID = sender.DeviceID
	tn.Invites[invite.InviteID] = invite
	result := roster(tn)
	result.DeviceID = sender.DeviceID
	return result, nil
}

func (m *Manager) uidInviteAuthorityLocked(id string) (*Tailnet, error) {
	if m.closed || m.poisoned {
		return nil, fail("MEMBERSHIP_STORE_INVALID")
	}
	tn := m.store.Tailnets[id]
	if tn == nil {
		return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
	}
	if tn.Closed {
		return nil, fail("MEMBER_REVOKED")
	}
	if !isAuthority(tn.Authority, m.self) || !m.valid(tn, time.Now()) {
		return nil, fail("AUTHORITY_REQUIRED")
	}
	return tn, nil
}

func (m *Manager) checkUIDInviteLocked(pin Authority, p RedeemParams, sender Sender, peer string) (Invite, error) {
	tn, err := m.uidInviteAuthorityLocked(p.Invite.TailnetID)
	if err != nil {
		return Invite{}, err
	}
	if p.Invite.Version != 2 {
		return Invite{}, fail("INVITE_VERSION_UNSUPPORTED")
	}
	if pin != tn.Authority || p.Invite.Authority != pin || p.Invite.AuthorityKeyFingerprint != serverKeyFingerprint(pin.ServerPublic) {
		return Invite{}, fail("AUTHORITY_PIN_MISMATCH")
	}
	invite, ok := tn.Invites[p.Invite.InviteID]
	if !ok || invite.OrgBinding == nil || p.Invite.OrgBinding == nil || *invite.OrgBinding != *p.Invite.OrgBinding ||
		invite.Authority == nil || *invite.Authority != pin || subtle.ConstantTimeCompare([]byte(p.Invite.Token), []byte(invite.Token)) != 1 ||
		p.Invite.Owner != invite.Owner || p.Invite.ExpiresAtMs != invite.ExpiresAtMs || invite.State == "revoked" {
		return Invite{}, fail("INVITE_INVALID")
	}
	if time.Now().UnixMilli() >= invite.ExpiresAtMs {
		return Invite{}, fail("INVITE_EXPIRED")
	}
	if !public(peer) || peer == sender.MasterPublic || peer == sender.ServerPublic ||
		len(p.ClientPublicByServer) != 1 || p.ClientPublicByServer[pin.ServerPublic] != peer ||
		sender.DeviceID == m.self.DeviceID || !address(sender.Address, sender.ServerPublic, false) {
		return Invite{}, fail("MEMBER_CONFLICT")
	}
	if invite.State == "redeemed" && invite.DeviceID != sender.DeviceID {
		return Invite{}, fail("INVITE_CONSUMED")
	}
	row, exists := tn.Members[sender.DeviceID]
	if (exists && row.State != "active") || (!exists && invite.State == "redeemed") {
		return Invite{}, fail("MEMBER_REVOKED")
	}
	knownPeer := row.ClientPublicByServer[pin.ServerPublic]
	if exists && (!sameIdentity(row, sender) || ((knownPeer != "" || invite.State == "redeemed") && knownPeer != peer)) {
		return Invite{}, fail("MEMBER_CONFLICT")
	}
	return invite, nil
}

func (m *Manager) redeemUIDInvite(ctx context.Context, pin Authority, r Request, peer string) (json.RawMessage, error) {
	var p RedeemParams
	_ = json.Unmarshal(r.Params, &p)
	sender := *r.Sender
	m.mu.Lock()
	invite, err := m.checkUIDInviteLocked(pin, p, sender, peer)
	provider := m.orgInviteProvider
	m.mu.Unlock()
	if err != nil {
		return nil, err
	}
	if provider == nil || ctx.Err() != nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	call := OrgInviteCallback{Phase: "authorize", TailnetID: p.Invite.TailnetID, TailnetInviteID: invite.InviteID,
		OrgBinding: *invite.OrgBinding, Authority: pin, Sender: sender, Peer: peer, IDToken: p.IDToken}
	answer, err := provider(ctx, call)
	if ctx.Err() != nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	if err != nil || !validOrgInviteSubject(answer.Subject) || answer.Committed {
		return nil, fail("INVITE_INVALID")
	}
	data, err := m.commitUIDDevice(ctx, pin, p, sender, peer, answer.Subject)
	if err != nil {
		return nil, err
	}
	if err := m.checkUIDCommit(ctx, pin, p, sender, peer, answer.Subject); err != nil {
		return nil, err
	}
	call.Phase, call.IDToken = "commit", ""
	call.Issuer, call.UID = answer.Subject.Issuer, answer.Subject.UID
	committed, err := provider(ctx, call)
	if err != nil || !committed.Committed || committed.Subject != (OrgInviteSubject{}) {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	if err := m.checkUIDCommit(ctx, pin, p, sender, peer, answer.Subject); err != nil {
		return nil, err
	}
	return data, nil
}

func (m *Manager) checkUIDCommit(ctx context.Context, pin Authority, p RedeemParams, sender Sender, peer string, subject OrgInviteSubject) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if ctx.Err() != nil {
		return fail("AUTHORITY_UNREACHABLE")
	}
	invite, err := m.checkUIDInviteLocked(pin, p, sender, peer)
	if err != nil {
		return err
	}
	if invite.Subject == nil || *invite.Subject != subject {
		return fail("INVITE_INVALID")
	}
	return nil
}

func (m *Manager) commitUIDDevice(ctx context.Context, pin Authority, p RedeemParams, sender Sender, peer string, subject OrgInviteSubject) (json.RawMessage, error) {
	m.mu.Lock()
	data, revision, err := m.recordUIDDeviceLocked(ctx, pin, p, sender, peer, subject)
	hook := m.changed
	m.mu.Unlock()
	if hook != nil {
		if err == nil && revision != 0 {
			hook(p.Invite.TailnetID, revision, "")
		} else if Code(err) == "MEMBERSHIP_STORE_INVALID" {
			hook(p.Invite.TailnetID, revision, Code(err))
		}
	}
	return data, err
}

func (m *Manager) recordUIDDeviceLocked(ctx context.Context, pin Authority, p RedeemParams, sender Sender, peer string, subject OrgInviteSubject) (json.RawMessage, uint64, error) {
	if ctx.Err() != nil {
		return nil, 0, fail("AUTHORITY_UNREACHABLE")
	}
	invite, err := m.checkUIDInviteLocked(pin, p, sender, peer)
	if err != nil {
		return nil, 0, err
	}
	if invite.Subject != nil && *invite.Subject != subject {
		return nil, 0, fail("INVITE_INVALID")
	}
	normal := marshal(struct {
		TailnetID       string           `json:"tailnetId"`
		TailnetInviteID string           `json:"tailnetInviteId"`
		OrgBinding      OrgBinding       `json:"orgBinding"`
		Authority       Authority        `json:"authority"`
		Sender          Sender           `json:"sender"`
		Peer            string           `json:"peer"`
		Subject         OrgInviteSubject `json:"subject"`
	}{p.Invite.TailnetID, invite.InviteID, *invite.OrgBinding, pin,
		Sender{Owner: sender.Owner, DeviceID: sender.DeviceID, MasterPublic: sender.MasterPublic, ServerPublic: sender.ServerPublic}, peer, subject})
	if receipt, ok := m.store.Operations[p.OperationID]; ok {
		if receipt.Op != "invite-redeem" || string(receipt.Request) != string(normal) {
			return nil, 0, fail("OPERATION_CONFLICT")
		}
		return receipt.Result, 0, nil
	}
	next := cloneStore(m.store)
	tn := next.Tailnets[p.Invite.TailnetID]
	var result Roster
	var revision uint64
	if invite.Subject == nil {
		invite.Subject = &subject
		keys := tn.Members[sender.DeviceID].ClientPublicByServer
		if keys == nil {
			keys = p.ClientPublicByServer
		} else {
			keys[pin.ServerPublic] = peer
		}
		result, err = m.recordRedeemedDevice(tn, invite, sender, keys)
		if err != nil {
			return nil, 0, err
		}
		revision = tn.Revision
	} else {
		result = roster(tn)
		result.DeviceID = sender.DeviceID
	}
	if _, err := bounded(roster(tn)); err != nil {
		return nil, 0, err
	}
	data, err := bounded(result)
	if err != nil {
		return nil, 0, err
	}
	next.Operations[p.OperationID] = Receipt{p.OperationID, "invite-redeem", tn.TailnetID, normal, data}
	if err := m.commit(next); err != nil {
		return nil, m.store.Tailnets[tn.TailnetID].Revision, err
	}
	return data, revision, nil
}

func bounded(v any) (json.RawMessage, error) {
	b := marshal(v)
	if len(b) > MaxFrame-1024 {
		return nil, fail("MEMBERSHIP_LIMIT_EXCEEDED")
	}
	return b, nil
}
