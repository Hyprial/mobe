// Control frames require a newline. Deadline/EOF fragments are transport failures;
// diagnostics retain only the received byte count, never the partial payload.
// ServeControl hands list exchanges and address notices the connection itself. They last
// for many frames, so they have no line in the control log, which has one per request.
// An announcement after a verified join can advance the authority's revision.
// Wake the refresh loop on a newer revision, even while another network is slow.
// The receipt alone never refreshes a lease or allows a direct message.
// dmRoster: when the answer has a newer revision, the refresh worker loads that roster
// at once and the same answer is checked again, so a roster change does not refuse
// messages until the next tick. The read and the wait share one time limit.
// A roster fetch without an answer is tried again after 2, 4 and 8 seconds, then at the
// next tick. Until those tries are used up, a roster within its lease stays in use.
// A failed regular fetch counts as a try; a refusal the authority sent ends the tries.
package membership

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"net"
	"slices"
	"sort"
	"sync"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/addressbook"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/outbound"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/redeemproof"
	"tailscale.com/types/key"
)

func response(r Request, data json.RawMessage, err error) Response {
	out := Response{V: r.V, Event: "membership-result", RequestID: r.RequestID, Op: r.Op, Data: data}
	if err != nil {
		out.Event = "error"
		out.Data = nil
		out.Code = Code(err)
		out.Message = "Membership operation failed."
	}
	return out
}

// ServeControl handles exactly one bounded frame. The engine owns the listener
// and resolves peer from the actual Tailcat transport, never request JSON.
func (m *Manager) ServeControl(conn net.Conn, peer string) {
	defer conn.Close()
	trace, raw := m.requests.control.Serve(), conn
	conn = trace.Wrap(conn)
	defer func() { trace.Done() }()
	deadline := time.Now().Add(Timeout)
	_ = conn.SetDeadline(deadline)
	frame, _, err := readControlFrame(conn)
	if err != nil {
		return
	}
	if m.addresses.Serve(raw, frame, peer, deadline) || m.roster.Serve(raw, frame, peer, deadline) {
		trace = nil
		return
	}
	r, err := Parse(frame, true)
	trace.Request(r.Op, r.RequestID, err)
	if err == nil && r.Op == "replica-offer" {
		data, err := m.acceptReplica(r, peer)
		_ = json.NewEncoder(conn).Encode(response(r, data, err))
		return
	}
	if err == nil && r.Op == dmRosterOp {
		ctx, cancel := context.WithDeadline(context.Background(), deadline)
		defer cancel()
		data, err := m.publishDMRoster(ctx, r, peer)
		_ = json.NewEncoder(conn).Encode(response(r, data, err))
		return
	}
	if err == nil && r.Op == memberSigningKeyOp {
		data, err := m.acceptSigningKey(r, peer)
		_ = json.NewEncoder(conn).Encode(response(r, data, err))
		return
	}
	if err == nil && exchangeOp(r.Op) {
		m.mu.Lock()
		server := m.proofKeys.server
		m.mu.Unlock()
		handle := m.redeem
		if checkOp(r.Op) {
			handle = m.checkInvite
		}
		data, err := handle(conn, r, peer, server, m.derive, deadline)
		if r.Op == previewOp {
			r.V = PeerVersion
			_ = json.NewEncoder(conn).Encode(response(r, data, err))
			return
		}
		m.mu.Lock()
		hook := m.changed
		id, _ := paramsIdentity(r)
		rev := uint64(0)
		if tn := m.store.Tailnets[id]; tn != nil {
			rev = tn.Revision
		}
		m.mu.Unlock()
		if hook != nil && (err == nil || Code(err) == "MEMBERSHIP_STORE_INVALID") {
			code := ""
			if err != nil {
				code = Code(err)
			}
			hook(id, rev, code)
		}
		r.V = PeerVersion
		_ = json.NewEncoder(conn).Encode(response(r, data, err))
		return
	}
	var data json.RawMessage
	if err == nil {
		m.mu.Lock()
		if m.closed {
			err = fail("MEMBERSHIP_STORE_INVALID")
		} else {
			data, err = m.localLocked(r, *r.Sender, peer, true)
		}
		hook := m.changed
		id, _ := paramsIdentity(r)
		rev := uint64(0)
		if tn := m.store.Tailnets[id]; tn != nil {
			rev = tn.Revision
		}
		m.mu.Unlock()
		if hook != nil && ((err == nil && r.Op != "roster-fetch") || Code(err) == "MEMBERSHIP_STORE_INVALID") {
			code := ""
			if err != nil {
				code = Code(err)
			}
			hook(id, rev, code)
		}
	}
	r.V = PeerVersion
	_ = json.NewEncoder(conn).Encode(response(r, data, err))
}

type OrgRead struct {
	Scope   AdmissionFetchParams
	Purpose string
	Header  keys.RosterHeader
	Opening bool
	Value   string
}

func (m *Manager) WithRosterPeer(scope AdmissionFetchParams, peer, authority string, apply func(string, string) (string, error)) (string, error) {
	before, err := m.RosterEvidence(scope, peer)
	if err != nil {
		return "", err
	}
	if authority != before.Authority.DeviceID {
		return "", fail("BAD_REQUEST")
	}
	for _, row := range before.Members {
		if row.DeviceID != peer {
			continue
		}
		value, err := apply(row.MasterPublic, row.ServerPublic)
		if err != nil {
			return "", fail("BAD_REQUEST")
		}
		after, err := m.RosterEvidence(scope, peer)
		if err != nil {
			return "", err
		}
		if !before.SameSnapshot(after) {
			return "", fail("MEMBER_CONFLICT")
		}
		return value, nil
	}
	return "", fail("MEMBER_UNKNOWN")
}

func (m *Manager) dmRosterAccessLocked(tn *Tailnet) error {
	code, tries := m.codes[tn.TailnetID], m.retries[tn.TailnetID].tries
	retrying := code == "AUTHORITY_UNREACHABLE" && tries > 0 && tries <= len(rosterRetryDelays)
	if !tn.Closed && (code == "" || retrying) && m.valid(tn, time.Now()) {
		return nil
	}
	if !tn.Closed && m.activeIdentityLocked(tn) && !isAuthority(tn.Authority, m.self) {
		switch code {
		case "", "MEMBERSHIP_LEASE_EXPIRED":
			return fail("MEMBERSHIP_LEASE_EXPIRED")
		case "AUTHORITY_UNREACHABLE":
			return fail(code)
		}
	}
	return fail("MEMBER_REVOKED")
}

func (m *Manager) dmRoster(ctx context.Context, r Request) (json.RawMessage, error) {
	ctx, cancel := context.WithTimeout(ctx, Timeout)
	defer cancel()
	var params DMRosterParams
	_ = json.Unmarshal(r.Params, &params)
	m.mu.Lock()
	tn := m.store.Tailnets[params.TailnetID]
	if tn == nil {
		m.mu.Unlock()
		return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
	}
	if err := m.dmRosterAccessLocked(tn); err != nil {
		m.mu.Unlock()
		return nil, err
	}
	pin, self, network := tn.Authority, m.self, m.keySchedule.Current(tn.TailnetID)
	refused := params.SigningKeys && m.keySchedule.KeysRefused(tn.TailnetID, pin.DeviceID)
	m.mu.Unlock()
	if isAuthority(pin, self) {
		return m.publishDMRoster(ctx, r, "")
	}
	if refused {
		return nil, fail("PEER_UPGRADE_REQUIRED")
	}
	data, err := m.exchange(ctx, pin, r, self)
	if err != nil {
		return nil, m.keyedReadError(params, pin, network, err)
	}
	var out DMRoster
	_ = json.Unmarshal(data, &out)
	if out.TailnetID != params.TailnetID || out.SpaceID != params.SpaceID || out.AuthorityDeviceID != pin.DeviceID {
		return nil, fail("AUTHORITY_PIN_MISMATCH")
	}
	err = m.acceptDMRoster(ctx, params, pin, network, out)
	var behind *rosterBehind
	if errors.As(err, &behind) && m.awaitRoster(ctx, behind) {
		err = m.acceptDMRoster(ctx, params, pin, network, out)
	}
	if err != nil {
		return nil, err
	}
	return data, nil
}

func (m *Manager) dmQueryLocked(r Request, peer string, params AdmissionFetchParams) (*DMRosterQuery, error) {
	if r.Sender != nil {
		if _, err := m.localLocked(r, *r.Sender, peer, true); err != nil {
			return nil, err
		}
	}
	tn, err := m.authorityLocked(params.TailnetID)
	if err != nil {
		return nil, err
	}
	if !m.valid(tn, time.Now()) || m.codes[params.TailnetID] != "" {
		return nil, fail("MEMBER_REVOKED")
	}
	pin := tn.Authority
	query := &DMRosterQuery{
		Authority:       dmDevice{pin.DeviceID, pin.Owner, pin.MasterPublic, pin.ServerPublic},
		TailnetRevision: tn.Revision, Grants: []dmGrant{},
	}
	for id, record := range tn.Invites {
		if record.State != InviteStateRedeemed {
			continue
		}
		row, err := record.decision(tn.TailnetID, id)
		if err != nil {
			return nil, err
		}
		member, ok := tn.Members[row.DeviceID]
		if !ok || member.State != "active" || member.Owner != row.Owner || member.MasterPublic != row.MasterPublic || member.ServerPublic != row.ServerPublic ||
			member.ClientPublicByServer[pin.ServerPublic] != row.Peer {
			continue
		}
		query.Grants = append(query.Grants, dmGrant{row, record.ExistingMember})
	}
	sort.Slice(query.Grants, func(i, j int) bool { return query.Grants[i].Decision.InviteID < query.Grants[j].Decision.InviteID })
	if r.Sender != nil && !query.bound(params, r.Sender.DeviceID, "", true) {
		return nil, fail("MEMBER_UNKNOWN")
	}
	return query, nil
}

func (q *DMRosterQuery) bound(params AdmissionFetchParams, deviceID, uid string, verified bool) bool {
	subject, known, proven := "", map[string]bool{}, map[string]bool{}
	for _, grant := range q.Grants {
		row := grant.Decision
		if row.DeviceID != deviceID || (row.SpaceID != params.SpaceID && row.SpaceID != params.TailnetID) {
			continue
		}
		known[row.SpaceID] = true
		if row.BoundSubject == "" {
			continue
		}
		if proven[row.SpaceID] || (subject != "" && subject != row.BoundSubject) {
			return false
		}
		subject, proven[row.SpaceID] = row.BoundSubject, true
	}
	return known[params.TailnetID] && known[params.SpaceID] &&
		(verified || (proven[params.TailnetID] && proven[params.SpaceID])) &&
		(uid == "" || subject == "" || uid == "u."+subject)
}

type dmSeats struct {
	ScopeRevision string   `json:"scopeRevision"`
	Seats         []dmSeat `json:"seats"`
}

func (m *Manager) publishDMRoster(ctx context.Context, r Request, peer string) (json.RawMessage, error) {
	ctx, cancel := context.WithTimeout(ctx, Timeout)
	defer cancel()
	var request DMRosterParams
	_ = json.Unmarshal(r.Params, &request)
	params := AdmissionFetchParams{request.TailnetID, request.SpaceID}
	m.mu.Lock()
	query, err := m.dmQueryLocked(r, peer, params)
	provider, sender := m.admissionDescription, m.self
	m.mu.Unlock()
	if err != nil {
		return nil, err
	}
	if provider == nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	if r.Sender != nil {
		sender = *r.Sender
	}
	snapshot, err := bounded(query)
	if err != nil {
		return nil, err
	}
	data, err := provider(ctx, AdmissionRead{params, query}, sender)
	if err != nil {
		return nil, err
	}
	var proof dmSeats
	if ctx.Err() != nil || decodeFields(data, &proof, true) != nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	current, err := m.dmQueryLocked(r, peer, params)
	if err != nil {
		return nil, err
	}
	if !bytes.Equal(snapshot, marshal(current)) {
		return nil, fail("MEMBER_CONFLICT")
	}
	tn := m.store.Tailnets[params.TailnetID]
	out := DMRoster{
		TailnetID: params.TailnetID, SpaceID: params.SpaceID, AuthorityDeviceID: tn.Authority.DeviceID,
		TailnetRevision: tn.Revision, ScopeRevision: proof.ScopeRevision,
	}
	for _, seat := range proof.Seats {
		if seat.DeviceID != out.AuthorityDeviceID && !current.bound(params, seat.DeviceID, seat.UID, seat.AccountVerified) {
			return nil, fail("MEMBER_UNKNOWN")
		}
		member := tn.Members[seat.DeviceID]
		out.Members = append(out.Members, dmMember{
			DeviceID: seat.DeviceID, UID: seat.UID, Owner: member.Owner, MasterPublic: member.MasterPublic, ServerPublic: member.ServerPublic,
			AddedAt: seat.AddedAt, ACLAddedAt: seat.ACLAddedAt, State: member.State,
		})
	}
	sort.Slice(out.Members, func(i, j int) bool { return out.Members[i].DeviceID < out.Members[j].DeviceID })
	out.Revision = out.fingerprint()
	for i := range out.Members {
		out.Members[i].Revision = out.Revision
	}
	if err := checkDMDevices(tn, out, sender.DeviceID); err != nil {
		return nil, err
	}
	if request.SigningKeys {
		m.addSigningKeysLocked(&out)
	}
	result, err := bounded(out)
	if err == nil {
		err = ValidateResult(dmRosterOp, result)
	}
	if request.SigningKeys && r.Sender != nil && Code(err) == "BAD_REQUEST" {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	return result, err
}

func (m *Manager) sameAuthority(a, b Authority) bool {
	if m.addresses != nil {
		b.Address = a.Address
	}
	return a == b
}

func (m *Manager) openAddresses(dial Dial, on bool) {
	m.addresses = addressbook.Open(on, m.path+".addresses", rosterHost{m}, m.self.Address, func(a, server string) bool { return address(a, server, false) })
	if m.addresses != nil && dial != nil {
		m.dial = func(ctx context.Context, a Authority) (net.Conn, error) {
			return m.addresses.Try(ctx, a.ServerPublic, a.Address, func(ctx context.Context, address string) (net.Conn, error) {
				a.Address = address
				return dial(ctx, a)
			})
		}
	}
}

func (m *Manager) ExchangeRedemption(ctx context.Context, pin Authority, r Request) (json.RawMessage, error) {
	var p RedeemParams
	if r.Op != "invite-redeem" || decodeParams(r.Params, &p) != nil || !validInviteV3(p.Invite) {
		return nil, fail("BAD_REQUEST")
	}
	if p.Invite.Authority != pin {
		return nil, fail("AUTHORITY_PIN_MISMATCH")
	}
	m.mu.Lock()
	self := m.self
	m.mu.Unlock()
	return m.exchangeVersion(ctx, pin, r, self, PeerVersion)
}

func (m *DecisionStore) ServeRedemption(conn net.Conn, peer string, server key.NodePrivate, derive Derive) {
	defer conn.Close()
	deadline := time.Now().Add(Timeout)
	if conn.SetDeadline(deadline) != nil {
		return
	}
	frame, _, err := readControlFrame(conn)
	if err != nil {
		return
	}
	r, err := parseVersion(frame, true, PeerVersion)
	var data json.RawMessage
	if err == nil {
		if checkOp(r.Op) {
			data, err = m.checkInvite(conn, r, peer, server, derive, deadline)
		} else if r.Op != "invite-redeem" {
			err = fail("BAD_REQUEST")
		} else {
			data, err = m.redeem(conn, r, peer, server, derive, deadline)
		}
	}
	r.V = PeerVersion
	_ = json.NewEncoder(conn).Encode(response(r, data, err))
}

func (m *Manager) exchange(ctx context.Context, pin Authority, r Request, self Sender) (json.RawMessage, error) {
	return m.exchangeVersion(ctx, pin, r, self, PeerVersion)
}

func (m *Manager) exchangeVersion(ctx context.Context, pin Authority, r Request, self Sender, version int, checks ...func() bool) (_ json.RawMessage, failure error) {
	current := func() bool {
		for _, check := range checks {
			if !check() {
				return false
			}
		}
		return true
	}
	if m.dial == nil || !current() {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	ctx, cancel := context.WithTimeout(ctx, Timeout)
	defer cancel()
	trace := m.requests.control.Ask(r.Op, r.RequestID)
	defer askDone(trace, &failure)
	conn, err := m.dial(ctx, pin)
	if err != nil {
		if Code(err) == "AUTHORITY_UNREACHABLE" {
			return nil, err
		}
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	defer conn.Close()
	conn = trace.Wrap(conn)
	deadline, _ := ctx.Deadline()
	_ = conn.SetDeadline(deadline)
	done := context.AfterFunc(ctx, func() { conn.Close() })
	defer done()
	r.V = version
	r.Sender = &self
	if !current() {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	if err := json.NewEncoder(conn).Encode(r); err != nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	result, err := readReply(ctx, conn, r)
	if err != nil {
		return nil, err
	}
	if version == PeerVersion && exchangeOp(r.Op) && result.Event != "error" {
		if result.Event != "invite-challenge" || result.Code != "" {
			return nil, fail("BAD_REQUEST")
		}
		answer := m.answerChallenge
		if checkOp(r.Op) {
			answer = m.answerCheck
		}
		if err := answer(conn, r, pin, self, result.Data); err != nil {
			return nil, err
		}
		result, err = readReply(ctx, conn, r)
		if err != nil {
			return nil, err
		}
	}
	if result.Event == "error" {
		if result.Code == "" {
			return nil, fail("BAD_REQUEST")
		}
		return nil, &Error{Value: result.Code, Remote: true}
	}
	if result.Event != "membership-result" || result.Data == nil || ValidateResult(r.Op, result.Data) != nil {
		return nil, fail("BAD_REQUEST")
	}
	if version == PeerVersion && (r.Op == "invite-redeem" || r.Op == confirmOp) {
		var p RedeemParams
		if result.Code != "" || json.Unmarshal(r.Params, &p) != nil || !validRedemptionRoster(result.Data, p, self) {
			return nil, fail("BAD_REQUEST")
		}
	}
	if time.Now().After(deadline) {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	return result.Data, nil
}
func (m *Manager) noteFailure(id string, err error) {
	code := Code(err)
	m.mu.Lock()
	m.retryRosterLocked(id, err)
	m.codes[id] = code
	// A definitive revocation or invalid snapshot cannot keep stale admission.
	if code == "MEMBERSHIP_STORE_INVALID" || code == "MEMBER_REVOKED" || code == "MEMBER_UNKNOWN" || code == "ROSTER_ROLLBACK" || code == "AUTHORITY_PIN_MISMATCH" {
		delete(m.leases, id)
		m.roster.Refused(id)
	}
	hook := m.changed
	rev := uint64(0)
	if tn := m.store.Tailnets[id]; tn != nil {
		rev = tn.Revision
	}
	m.mu.Unlock()
	if hook != nil {
		hook(id, rev, code)
	}
}

func (m *Manager) queueAnnouncedRoster(id string, pin Authority, data json.RawMessage) {
	var receipt announceResult
	if json.Unmarshal(data, &receipt) != nil || receipt.TailnetID != id || receipt.Member.State != "active" ||
		receipt.Member.Revision == 0 || receipt.Member.Revision > receipt.Revision {
		return
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	tn := m.store.Tailnets[id]
	if tn == nil || tn.Closed || tn.Authority != pin || !m.activeIdentityLocked(tn) ||
		!sameIdentity(receipt.Member, m.self) || receipt.Revision <= tn.Revision {
		return
	}
	m.queueRosterLocked(id, pendingRoster{pin, receipt.Revision})
}

func (m *Manager) queueRosterLocked(id string, hint pendingRoster) {
	if m.pendingRosters == nil {
		m.pendingRosters = make(map[string]pendingRoster)
	}
	if prev := m.pendingRosters[id]; prev.pin != hint.pin || prev.revision < hint.revision {
		m.pendingRosters[id] = hint
		select {
		case m.rosterWake <- struct{}{}:
		default:
		}
	}
}

func (m *Manager) hasPendingRosters() bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	for _, retry := range m.retries {
		if !retry.due.IsZero() && !time.Now().Before(retry.due) {
			return true
		}
	}
	return len(m.pendingRosters) != 0
}

func (m *Manager) rosterPendingFor(id string) bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	_, pending := m.pendingRosters[id]
	return pending
}

// Run refreshes without a daemon maintenance tick. Expiry checks are separate
// from network calls so an unreachable authority cannot delay stream closure.
func (m *Manager) Run(ctx context.Context) {
	var exchange sync.WaitGroup
	defer exchange.Wait()
	exchange.Go(func() { m.roster.Run(ctx) })
	ticker := time.NewTicker(time.Second)
	defer ticker.Stop()
	refresh := time.NewTicker(60 * time.Second)
	defer refresh.Stop()
	workerDone := make(chan struct{}, 1)
	announcements := make(chan struct{}, 1)
	running, periodic := false, false
	start := func(work func()) {
		running = true
		go func() { work(); workerDone <- struct{}{} }()
	}
	start(func() { m.refresh(ctx, false, announcements) })
	for {
		select {
		case <-ctx.Done():
			if running {
				<-workerDone
			}
			return
		case <-workerDone:
			running = false
		case <-refresh.C:
			periodic = true
		case <-m.rosterWake:
		case <-ticker.C:
			m.Expire()
			m.addresses.Step(ctx, exchange.Go)
		}
		if running && !periodic && m.hasPendingRosters() {
			select {
			case announcements <- struct{}{}:
			default:
			}
		}
		if !running && (periodic || m.hasPendingRosters()) {
			announcedOnly := !periodic
			start(func() { m.refresh(ctx, announcedOnly, announcements) })
			periodic = false
		} else if !running && m.takeKeysPending() {
			start(func() { m.submitPendingKeys(ctx) })
		}
	}
}
func (m *Manager) Refresh(ctx context.Context) {
	m.refresh(ctx, false, nil)
}

func (m *Manager) refreshTargets(announcedOnly bool, active map[string]bool) []string {
	m.mu.Lock()
	defer m.mu.Unlock()
	ids := []string{}
	if announcedOnly {
		for id, hint := range m.pendingRosters {
			if active[id] {
				continue
			}
			delete(m.pendingRosters, id)
			tn := m.store.Tailnets[id]
			if tn != nil && hint.pin == tn.Authority && hint.revision > tn.Revision && !tn.Closed && m.activeIdentityLocked(tn) {
				ids = append(ids, id)
			}
		}
		return m.dueRetriesLocked(ids, active)
	}
	for id := range m.store.Tailnets {
		if !m.suspended[id] {
			ids = append(ids, id)
		}
	}
	m.pendingRosters = nil
	return ids
}

func (m *Manager) dueRetriesLocked(ids []string, active map[string]bool) []string {
	for id, retry := range m.retries {
		if active[id] || retry.due.IsZero() || time.Now().Before(retry.due) {
			continue
		}
		retry.due = time.Time{}
		m.retries[id] = retry
		tn := m.store.Tailnets[id]
		if m.codes[id] == "AUTHORITY_UNREACHABLE" && tn != nil && !tn.Closed && !m.suspended[id] && !slices.Contains(ids, id) {
			ids = append(ids, id)
		}
	}
	return ids
}

func (m *Manager) refresh(ctx context.Context, announcedOnly bool, announcements <-chan struct{}) {
	m.refreshMu.Lock()
	defer m.refreshMu.Unlock()
	active := make(map[string]bool)
	done := make(chan string)
	start := func(only bool) {
		for _, id := range m.refreshTargets(only, active) {
			if ctx.Err() != nil {
				return
			}
			active[id] = true
			go func() {
				m.refreshTailnet(ctx, id, only)
				done <- id
			}()
		}
	}
	start(announcedOnly)
	for len(active) > 0 {
		select {
		case id := <-done:
			delete(active, id)
			if announcements != nil && ctx.Err() == nil && m.rosterPendingFor(id) {
				start(true)
			}
		case <-announcements:
			if ctx.Err() == nil {
				start(true)
			}
		}
	}
}
func (m *Manager) refreshTailnet(ctx context.Context, id string, announcedOnly bool) {
	_, err := m.Execute(ctx, Request{V: ProtocolVersion, Op: "roster-fetch", RequestID: randomToken(), Params: marshal(FetchParams{id})})
	if err != nil || announcedOnly {
		return
	}
	m.mu.Lock()
	tn := m.store.Tailnets[id]
	need := false
	if tn != nil && m.valid(tn, time.Now()) {
		row := tn.Members[m.self.DeviceID]
		need = row.Address != m.self.Address
		for _, member := range tn.Members {
			if member.State == "active" && row.ClientPublicByServer[member.ServerPublic] == "" {
				need = true
			}
		}
	}
	addr := m.self.Address
	m.mu.Unlock()
	if need {
		_, _ = m.Execute(ctx, Request{V: ProtocolVersion, Op: "member-announce", RequestID: randomToken(), Params: marshal(AnnounceParams{randomToken(), id, addr, map[string]string{}})})
	}
	m.refreshAuthorityPeers(ctx, id)
	m.submitSigningKey(ctx, id, true)
}

func readReply(ctx context.Context, conn net.Conn, r Request) (Response, error) {
	frame, received, readErr := readControlFrame(conn)
	if readErr != nil {
		if ctx.Err() != nil {
			readErr = ctx.Err()
		}
		detail := outbound.ControlFailure(readErr)
		detail.BytesReceived = &received
		return Response{}, &Error{Value: "AUTHORITY_UNREACHABLE", Detail: &detail}
	}
	var result Response
	if Decode(frame, &result) != nil {
		return Response{}, fail("BAD_REQUEST")
	}
	if r.Op == dmRosterOp && (decodeFields(frame, &result, true) != nil ||
		(result.Event == "membership-result" && (result.Code != "" || result.Message != ""))) {
		return Response{}, fail("BAD_REQUEST")
	}
	if result.V != r.V {
		return Response{}, fail("PEER_UPGRADE_REQUIRED")
	}
	if result.RequestID != r.RequestID || result.Op != r.Op {
		return Response{}, fail("BAD_REQUEST")
	}
	return result, nil
}

func checkInviteAdmitPreconditions(store membershipStore[InvitationRecord], tn *Tailnet, invite InvitationRecord, s Sender, peer, selfServer string, keys map[string]string, hasDerive bool) error {
	if invite.SpaceID == tn.TailnetID {
		if _, exists := tn.Members[s.DeviceID]; exists {
			return fail("MEMBER_CONFLICT")
		}
		active, tombstoned := tn.Authority.Owner == s.Owner, false
		for _, member := range tn.Members {
			if member.Owner == s.Owner {
				active = active || member.State == "active"
				tombstoned = tombstoned || member.State == "tombstone"
			}
		}
		bound := invite.BoundOwner != "" && invite.BoundSubject != "" && invite.BoundClientPublic != ""
		if (active && !invite.ExistingMember) || (!active && tombstoned && !bound) ||
			(!active && !tombstoned && invite.ExistingMember) {
			return fail("MEMBER_CONFLICT")
		}
		incomingKeys := map[string]struct{}{
			s.MasterPublic: {},
			s.ServerPublic: {},
		}
		for _, derived := range keys {
			incomingKeys[derived] = struct{}{}
		}
		for _, otherTn := range store.Tailnets {
			for dev, row := range otherTn.Members {
				if row.State != "active" {
					continue
				}
				if dev == s.DeviceID {
					if row.Owner != s.Owner || row.MasterPublic != s.MasterPublic || row.ServerPublic != s.ServerPublic {
						return fail("MEMBER_CONFLICT")
					}
					continue
				}
				if _, hit := incomingKeys[row.MasterPublic]; hit {
					return fail("MEMBER_CONFLICT")
				}
				if _, hit := incomingKeys[row.ServerPublic]; hit {
					return fail("MEMBER_CONFLICT")
				}
				for _, derived := range row.ClientPublicByServer {
					if _, hit := incomingKeys[derived]; hit {
						return fail("MEMBER_CONFLICT")
					}
				}
			}
		}
		if !hasDerive {
			return fail("BAD_REQUEST")
		}
		return nil
	}
	row, ok := tn.Members[s.DeviceID]
	if !ok {
		if tn.Authority.Owner == s.Owner {
			return fail("MEMBER_CONFLICT")
		}
		for _, member := range tn.Members {
			if member.Owner == s.Owner {
				return fail("MEMBER_CONFLICT")
			}
		}
		return fail("MEMBER_UNKNOWN")
	}
	if !sameIdentity(row, s) {
		return fail("MEMBER_CONFLICT")
	}
	if row.State != "active" {
		return fail("MEMBER_REVOKED")
	}
	if peer == "" || row.ClientPublicByServer[selfServer] != peer {
		return fail("MEMBER_CONFLICT")
	}
	return nil
}

func inviteClaimsConflict(tn *Tailnet, invite InvitationRecord, s Sender) bool {
	child := invite.SpaceID != tn.TailnetID
	if !child && !invite.ExistingMember {
		return false
	}
	for _, prior := range tn.Invites {
		if prior.State != InviteStateRedeemed {
			continue
		}
		if child && prior.SpaceID == invite.SpaceID &&
			(prior.DeviceID == s.DeviceID || (!invite.ExistingMember && prior.Owner == s.Owner)) {
			return true
		}
		if invite.ExistingMember && prior.Owner == s.Owner && prior.BoundSubject != "" &&
			prior.BoundSubject != invite.BoundSubject && tn.Members[prior.DeviceID].State == "active" {
			return true
		}
	}
	return false
}

func sameInviteClaim(invite Invite, s Sender) bool {
	return invite.Owner == s.Owner &&
		invite.DeviceID == s.DeviceID &&
		invite.MasterPublic == s.MasterPublic &&
		invite.ServerPublic == s.ServerPublic
}

const (
	deviceProof = "device"
	masterProof = "master"
)

func proofKey(invite Invite) string {
	if invite.BoundClientPublic != "" {
		return deviceProof
	}
	return masterProof
}

type challengeData struct {
	ProofKey   string `json:"proofKey"`
	SpaceID    string `json:"spaceId"`
	Generation string `json:"generation"`
	Nonce      string `json:"nonce"`
}

type proofFrame struct {
	V         int    `json:"v"`
	Op        string `json:"op"`
	RequestID string `json:"requestId"`
	MAC       string `json:"mac"`
}

func decodeProofBytes(s string) ([32]byte, bool) {
	var value [32]byte
	if len(s) != base64.RawURLEncoding.EncodedLen(len(value)) {
		return value, false
	}
	n, err := base64.RawURLEncoding.Strict().Decode(value[:], []byte(s))
	return value, err == nil && n == len(value)
}

func proofContext(p RedeemParams, peer, master, scope, generation string, nonce [32]byte) redeemproof.Context {
	return redeemproof.Context{
		Peer: peer, AuthorityID: p.Invite.Authority.DeviceID,
		AuthorityServer: p.Invite.Authority.ServerPublic, TailnetID: p.Invite.TailnetID,
		SpaceID: scope, InviteID: p.Invite.InviteID, Generation: generation,
		MasterPublic: master, OperationID: p.OperationID, Challenge: nonce,
	}
}

func (m *Manager) answerChallenge(conn net.Conn, r Request, pin Authority, self Sender, data json.RawMessage) error {
	var challenge challengeData
	var p RedeemParams
	if DecodeFields(data, &challenge) != nil || !ID(challenge.SpaceID, 1024) || !ID(challenge.Generation, 128) || json.Unmarshal(r.Params, &p) != nil || p.Invite.Authority != pin {
		return fail("BAD_REQUEST")
	}
	nonce, ok := decodeProofBytes(challenge.Nonce)
	if !ok {
		return fail("BAD_REQUEST")
	}
	m.mu.Lock()
	master := m.proofKeys.master
	m.mu.Unlock()
	if master.IsZero() {
		return fail("INVITE_INVALID")
	}
	c := proofContext(p, p.ClientPublicByServer[pin.ServerPublic], self.MasterPublic, challenge.SpaceID, challenge.Generation, nonce)
	var mac [32]byte
	var err error
	switch challenge.ProofKey {
	case deviceProof:
		var server key.NodePublic
		if server.UnmarshalText([]byte(pin.ServerPublic)) != nil || server.String() != pin.ServerPublic {
			return fail("BAD_REQUEST")
		}
		derived, deriveErr := keys.DeriveClientPrivate(master, server)
		if deriveErr != nil {
			return fail("INVITE_INVALID")
		}
		c.MasterPublic = ""
		mac, err = redeemproof.ProveDevice(derived, c)
	case masterProof:
		mac, err = redeemproof.Prove(master, c)
	default:
		return fail("BAD_REQUEST")
	}
	if err != nil {
		return fail("INVITE_INVALID")
	}
	if json.NewEncoder(conn).Encode(proofFrame{PeerVersion, "invite-proof", r.RequestID, base64.RawURLEncoding.EncodeToString(mac[:])}) != nil {
		return fail("AUTHORITY_UNREACHABLE")
	}
	return nil
}

var zeroWriteReleaseCodes = map[string]string{
	"NO_WRITE_MEMBER_CONFLICT":           "MEMBER_CONFLICT",
	"NO_WRITE_ORG_ACTION_NOT_AUTHORIZED": "ORG_ACTION_NOT_AUTHORIZED",
	"NO_WRITE_INVITE_INVALID":            "INVITE_INVALID",
	"NO_WRITE_AUTHORITY_REQUIRED":        "AUTHORITY_REQUIRED",
}

func (m *Manager) fetchRoster(ctx context.Context, pins []Authority, r Request, self Sender) (json.RawMessage, error) {
	ctx, cancel := context.WithTimeout(ctx, Timeout)
	defer cancel()
	id, _ := paramsIdentity(r)
	var last error
	for i, pin := range pins {
		if ctx.Err() != nil {
			break
		}
		deadline, _ := ctx.Deadline()
		attempt, stop := context.WithTimeout(ctx, time.Until(deadline)/time.Duration(len(pins)-i))
		data, err := m.exchange(attempt, pin, r, self)
		stop()
		if err == nil {
			var snapshot Roster
			if Decode(data, &snapshot) != nil || !m.sameAuthority(snapshot.Authority, pin) || snapshot.TailnetID != id {
				return nil, fail("AUTHORITY_PIN_MISMATCH")
			}
			return data, nil
		}
		if Code(err) != "AUTHORITY_UNREACHABLE" && Code(err) != "AUTHORITY_REQUIRED" {
			return nil, err
		}
		last = err
	}
	if last == nil {
		last = fail("AUTHORITY_UNREACHABLE")
	}
	return nil, last
}
