package membership

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"sort"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/rosterexchange"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/signingkeys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/privatefs"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/strictjson"
)

func (m *membershipFile[I]) open(path string, self Sender, validate func(membershipStore[I]) error) error {
	if !filepath.IsAbs(path) || !validSender(self) {
		return fail("BAD_REQUEST")
	}
	dir := filepath.Dir(path)
	if os.MkdirAll(dir, 0700) != nil || privatefs.Directory(dir) != nil {
		return fail("MEMBERSHIP_STORE_INVALID")
	}
	unlock, err := privatefs.Lock(path + ".lock")
	if err != nil {
		return fail("MEMBERSHIP_STORE_INVALID")
	}
	m.path, m.unlock, m.self, m.validate = path, unlock, self, validate
	m.store = membershipStore[I]{SchemaVersion: 1, Tailnets: map[string]*storedTailnet[I]{}, Operations: map[string]Receipt{}}
	if _, err := os.Lstat(path); os.IsNotExist(err) {
		return nil
	} else if err != nil || privatefs.File(path) != nil {
		unlock()
		return fail("MEMBERSHIP_STORE_INVALID")
	}
	data, err := os.ReadFile(path)
	if err != nil || decodeStore(data, &m.store) != nil || validate(m.store) != nil {
		unlock()
		return fail("MEMBERSHIP_STORE_INVALID")
	}
	return nil
}

func OpenDecisionStore(path string, self Sender) (*DecisionStore, error) {
	m := &DecisionStore{}
	if err := m.open(path, self, validateDecisionStore); err != nil {
		return nil, err
	}
	return m, nil
}

func Open(path string, self Sender, derive Derive, dial Dial, signedRoster ...bool) (*Manager, error) {
	m := &Manager{derive: derive, dial: dial, leases: map[string]time.Time{}, codes: map[string]string{}, expanded: map[string]AnnounceParams{}, suspended: map[string]bool{}}
	m.rosterWake = make(chan struct{}, 1)
	m.rosterApplied = make(chan struct{})
	if err := m.open(path, self, validateDecisionStore); err != nil {
		return nil, err
	}
	m.timers = map[string]*time.Timer{}
	unlock := m.unlock
	if _, err := os.Lstat(path + ".announcements"); err == nil {
		data, readErr := os.ReadFile(path + ".announcements")
		if privatefs.File(path+".announcements") != nil || readErr != nil || decodeStore(data, &m.expanded) != nil || m.expanded == nil {
			unlock()
			return nil, fail("MEMBERSHIP_STORE_INVALID")
		}
		for id, p := range m.expanded {
			if !ID(id, 128) || p.OperationID != id || !ID(p.TailnetID, 1024) || p.ClientPublicByServer == nil {
				unlock()
				return nil, fail("MEMBERSHIP_STORE_INVALID")
			}
		}
	} else if !os.IsNotExist(err) {
		unlock()
		return nil, fail("MEMBERSHIP_STORE_INVALID")
	}
	m.roster = rosterexchange.Open(path+".signed-roster", rosterHost{m}, slices.Contains(signedRoster, true))
	_ = m.roster.Clean(func(org string) bool { return m.store.Tailnets[org] != nil })
	m.openAddresses(dial, slices.Contains(signedRoster, true))
	m.keyFile, m.keyFileErr = signingkeys.Load(path+".signing-keys", decodeStore)
	return m, nil
}
func decodeStore(data []byte, s any) error {
	if err := strictjson.Decode(data, s); err != nil {
		return err
	}
	return requireFields(data, reflect.TypeOf(s), false)
}

func withdrawApprovalsForLastDevices(tn *Tailnet, devices []string) {
	owners := map[string]bool{}
	for _, device := range devices {
		if member := tn.Members[device]; member.State == "active" {
			owners[member.Owner] = true
		}
	}
	for device, member := range tn.Members {
		if member.State == "active" && owners[member.Owner] && !slices.Contains(devices, device) {
			delete(owners, member.Owner)
		}
	}
	if len(owners) == 0 {
		return
	}
	for id, invite := range tn.Invites {
		if invite.State == InviteStateIssued && owners[invite.BoundOwner] {
			invite.State = InviteStateWithdrawn
			tn.Invites[id] = invite
		}
	}
}

func cloneStore[I any](s membershipStore[I]) membershipStore[I] {
	var out membershipStore[I]
	json.Unmarshal(marshal(s), &out)
	return out
}
func (m *membershipFile[I]) commit(next membershipStore[I]) error {
	if err := m.validate(next); err != nil {
		return err
	}
	if err := privatefs.Write(m.path, marshal(next)); err != nil {
		// A failure after rename can leave an uncertain commit. Do not keep
		// admitting from the old in-memory snapshot; require a fresh open.
		m.poisoned = true
		return fail("MEMBERSHIP_STORE_INVALID")
	}
	m.store = next
	return nil
}
func (m *Manager) backup() (string, error) {
	path := m.path + ".backup-" + randomToken()
	if err := privatefs.Write(path, marshal(m.store)); err != nil {
		return "", fail("MEMBERSHIP_BACKUP_FAILED")
	}
	return path, nil
}
func (tn *storedTailnet[I]) addRootMember(selfID string, s Sender, publicByServer map[string]string, derive Derive) error {
	if derive == nil {
		return fail("BAD_REQUEST")
	}
	derived, err := derive(s.ServerPublic)
	if err != nil {
		return err
	}
	local := tn.Members[selfID]
	if local.ClientPublicByServer == nil {
		return fail("MEMBERSHIP_STORE_INVALID")
	}
	tn.Revision++
	local.ClientPublicByServer[s.ServerPublic] = derived
	local.Revision = tn.Revision
	tn.Members[selfID] = local
	tn.Members[s.DeviceID] = Member{
		Owner: s.Owner, DeviceID: s.DeviceID, MasterPublic: s.MasterPublic, ServerPublic: s.ServerPublic,
		ClientPublicByServer: publicByServer, Address: s.Address, State: "active", Revision: tn.Revision,
	}
	return nil
}

func members[I any](tn *storedTailnet[I]) []Member {
	out := make([]Member, 0, len(tn.Members))
	for _, m := range tn.Members {
		out = append(out, m)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].DeviceID < out[j].DeviceID })
	return out
}
func roster[I any](tn *storedTailnet[I]) Roster {
	return Roster{TailnetID: tn.TailnetID, Authority: tn.Authority, Revision: tn.Revision, Members: members(tn), LeaseSeconds: 300, Closed: tn.Closed, ClosedAtMs: tn.ClosedAtMs}
}
func (m *Manager) activeIdentityLocked(tn *Tailnet) bool {
	local, ok := tn.Members[m.self.DeviceID]
	return !m.closed && !m.poisoned && !m.suspended[tn.TailnetID] && ok && local.State == "active" && sameIdentity(local, m.self)
}
func (m *Manager) valid(tn *Tailnet, now time.Time) bool {
	return m.activeIdentityLocked(tn) && (isAuthority(tn.Authority, m.self) || now.Before(m.leases[tn.TailnetID]))
}
func (m *Manager) admitsLocked(public string) bool {
	return m.reachesLocked(func(id string, row Member) bool { return m.connectionOfLocked(id, row, public) })
}
func (m *Manager) reachesLocked(wanted func(id string, row Member) bool) bool {
	for id, tn := range m.store.Tailnets {
		view, leased := m.viewLocked(tn), m.valid(tn, time.Now())
		for _, row := range tn.Members {
			if row.State == "active" && m.activeIdentityLocked(tn) && view.Admits(m.knownLocked(row), leased) && wanted(id, row) {
				return true
			}
		}
	}
	return false
}
func peerOf(r Member) rosterexchange.Member {
	return senderPeer(Sender{r.Owner, r.DeviceID, r.MasterPublic, r.ServerPublic, r.Address})
}
func (m *Manager) knownLocked(r Member) rosterexchange.Peer {
	return rosterexchange.Peer{Member: peerOf(r), Recorded: r.ClientPublicByServer[m.self.ServerPublic]}
}
func senderPeer(s Sender) rosterexchange.Member {
	return rosterexchange.Member{Owner: s.Owner, Device: s.DeviceID, MasterPublic: s.MasterPublic, ServerPublic: s.ServerPublic, Address: s.Address}
}
func (m *Manager) viewLocked(tn *Tailnet) rosterexchange.View {
	return m.roster.View(tn.TailnetID, senderPeer(m.self), isAuthority(tn.Authority, m.self), !tn.Closed, rosterexchange.Devices(tn.pins(), func(pin Authority) string { return pin.DeviceID }))
}
func (m *Manager) Admits(public string) bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	return !m.closed && m.admitsLocked(public)
}
func (m *Manager) AllowsAddress(addr string) bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	return !m.closed && addr != "" && m.reachesLocked(func(_ string, row Member) bool { return row.Address == addr })
}
func (m *Manager) readinessLocked() Readiness {
	return Readiness{Sidecar: !m.closed, Control: !m.closed, Member: m.reachesLocked(func(string, Member) bool { return true })}
}
func (m *Manager) SetDisconnect(disconnect func([]string)) { m.roster.SetDisconnect(disconnect) }
func (m *Manager) SignedRosterDamaged() bool               { return m.roster.Damaged() }
func (m *Manager) Roster() *rosterexchange.Exchange        { return m.roster }
func (m *Manager) Readiness() Readiness                    { m.mu.Lock(); defer m.mu.Unlock(); return m.readinessLocked() }

type orgDevice struct {
	dmDevice
	State    string `json:"state"`
	Revision uint64 `json:"revision"`
}

type OrgEvidence struct {
	TailnetID   string         `json:"tailnetId"`
	SpaceID     string         `json:"spaceId"`
	Role        string         `json:"role"`
	Revision    uint64         `json:"revision"`
	Lease       *int           `json:"leaseRemainingSeconds"`
	Authority   dmDevice       `json:"authority"`
	Members     []orgDevice    `json:"members"`
	Query       *DMRosterQuery `json:"query,omitempty"`
	SigningKeys *[]SigningKey  `json:"signingKeys,omitempty"`
}

func (m *Manager) RosterEvidence(scope AdmissionFetchParams, peer string) (OrgEvidence, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	tn := m.store.Tailnets[scope.TailnetID]
	if tn == nil {
		return OrgEvidence{}, fail("MEMBERSHIP_NOT_INITIALIZED")
	}
	if err := m.dmRosterAccessLocked(tn); err != nil {
		return OrgEvidence{}, err
	}
	pin := tn.Authority
	a := tn.Members[pin.DeviceID]
	if a.State != "active" || a.Owner != pin.Owner || a.MasterPublic != pin.MasterPublic || a.ServerPublic != pin.ServerPublic {
		return OrgEvidence{}, fail("AUTHORITY_PIN_MISMATCH")
	}
	if peer != "" && tn.Members[peer].State != "active" {
		return OrgEvidence{}, fail("MEMBER_REVOKED")
	}
	out := OrgEvidence{TailnetID: tn.TailnetID, SpaceID: scope.SpaceID, Role: "member", Revision: tn.Revision,
		Authority: dmDevice{pin.DeviceID, pin.Owner, pin.MasterPublic, pin.ServerPublic}}
	if isAuthority(pin, m.self) {
		query, err := m.dmQueryLocked(Request{}, "", scope)
		if err != nil {
			return OrgEvidence{}, err
		}
		query.Grants = slices.DeleteFunc(query.Grants, func(g dmGrant) bool { return g.Decision.BoundSubject == "" })
		if peer != "" && !query.bound(scope, peer, "", false) {
			return OrgEvidence{}, fail("MEMBER_UNKNOWN")
		}
		out.Role, out.Query, out.SigningKeys = "authority", query, &[]SigningKey{}
	} else {
		if peer != "" && peer != pin.DeviceID {
			return OrgEvidence{}, fail("AUTHORITY_PIN_MISMATCH")
		}
		seconds := int(time.Until(m.leases[scope.TailnetID]).Seconds())
		out.Lease = &seconds
	}
	for _, row := range members(tn) {
		device := dmDevice{row.DeviceID, row.Owner, row.MasterPublic, row.ServerPublic}
		out.Members = append(out.Members, orgDevice{device, row.State, row.Revision})
		if out.SigningKeys != nil && row.State == "active" {
			if key, ok := m.keyFile.Get(tn.TailnetID, row.DeviceID, m.keyMemberLocked); ok {
				*out.SigningKeys = append(*out.SigningKeys, SigningKey{row.DeviceID, key.DeviceUID, key.PublicKey})
			}
		}
	}
	return out, m.dmRosterAccessLocked(tn)
}

func (e OrgEvidence) Valid() bool {
	if !ID(e.TailnetID, 1024) || !ID(e.SpaceID, 1024) || e.Revision == 0 || e.Revision > MaxNumber || len(e.Members) == 0 || len(e.Members) > 1024 {
		return false
	}
	last, active := "", map[string]dmDevice{}
	for _, row := range e.Members {
		if row.DeviceID <= last || !ID(row.DeviceID, 1024) || !ID(row.Owner, 1024) || !public(row.MasterPublic) || !public(row.ServerPublic) || row.MasterPublic == row.ServerPublic ||
			row.Revision == 0 || row.Revision > e.Revision || (row.State != "active" && row.State != "tombstone") {
			return false
		}
		last = row.DeviceID
		if row.State == "active" {
			active[last] = row.dmDevice
		}
	}
	if e.Authority.DeviceID == "" || active[e.Authority.DeviceID] != e.Authority {
		return false
	}
	if e.Role == "member" {
		return e.Lease != nil && *e.Lease >= 0 && *e.Lease <= 300 && e.Query == nil && e.SigningKeys == nil
	}
	if e.Role != "authority" || e.Lease != nil || e.Query == nil || e.Query.Authority != e.Authority || e.Query.TailnetRevision != e.Revision || e.SigningKeys == nil {
		return false
	}
	last = ""
	for _, grant := range e.Query.Grants {
		d := grant.Decision
		if d.InviteID <= last || d.TailnetID != e.TailnetID || d.State != InviteStateRedeemed || d.BoundSubject == "" || !validInviteDecision(d) || active[d.DeviceID] != (dmDevice{d.DeviceID, d.Owner, d.MasterPublic, d.ServerPublic}) {
			return false
		}
		last = d.InviteID
	}
	last = ""
	for _, k := range *e.SigningKeys {
		if k.DeviceID <= last || active[k.DeviceID].DeviceID == "" || !k.key().Valid() {
			return false
		}
		last = k.DeviceID
	}
	return true
}

func (e OrgEvidence) SameSnapshot(other OrgEvidence) bool {
	e.Lease, other.Lease = nil, nil
	return reflect.DeepEqual(e, other)
}

func (m *Manager) statusLocked(id string) (Status, error) {
	out := Status{Readiness: m.readinessLocked(), Tailnets: []TailnetStatus{}}
	if id != "" && m.store.Tailnets[id] == nil {
		return out, fail("MEMBERSHIP_NOT_INITIALIZED")
	}
	for key, tn := range m.store.Tailnets {
		if id != "" && id != key {
			continue
		}
		view, active := m.viewLocked(tn), []rosterexchange.Peer{}
		s := TailnetStatus{TailnetID: key, Role: "member", Revision: tn.Revision, AuthorityDeviceID: tn.Authority.DeviceID, AuthorityDeviceIDs: tn.authorityIDs(), MemberReady: view.Admits(rosterexchange.Peer{Member: senderPeer(m.self)}, m.valid(tn, time.Now())), Closed: tn.Closed, Members: members(tn)}
		if link := m.syncLink(key); link != nil && link.member.DeviceID != "" {
			s.ReplicaPeer = &link.member
		}
		if isAuthority(tn.Authority, m.self) {
			s.Role = "authority"
		} else {
			n := min(300, max(0, int(time.Until(m.leases[key]).Seconds())))
			s.LeaseRemainingSeconds = &n
		}
		for _, r := range tn.Members {
			if r.State == "active" {
				s.ActiveCount++
				active = append(active, m.knownLocked(r))
			} else {
				s.TombstoneCount++
			}
		}
		if m.activeIdentityLocked(tn) {
			s.Standing = view.Standing(active)
		}
		code := m.codes[key]
		if !s.MemberReady {
			r, ok := tn.Members[m.self.DeviceID]
			if ok && r.State == "tombstone" || view.Removed(m.self.DeviceID) {
				code = "MEMBER_REVOKED"
			} else if trouble := view.Trouble(); trouble != "" {
				code = trouble
			} else if code == "" {
				code = "MEMBERSHIP_LEASE_EXPIRED"
			}
		}
		if code != "" {
			s.Code = &code
		}
		out.Tailnets = append(out.Tailnets, s)
	}
	sort.Slice(out.Tailnets, func(i, j int) bool { return out.Tailnets[i].TailnetID < out.Tailnets[j].TailnetID })
	return out, nil
}

func (r InvitationRecord) expired(nowMs int64) bool {
	return r.State == InviteStateIssued && nowMs >= r.ExpiresAtMs
}

func (r InvitationRecord) decision(tailnetID, inviteID string) (InviteDecision, error) {
	d := InviteDecision{
		BoundSubject: r.BoundSubject, InviteID: r.InviteID, Generation: r.Generation,
		TailnetID: tailnetID, SpaceID: r.SpaceID, State: r.State,
		Owner: r.Owner, DeviceID: r.DeviceID, Peer: r.Peer,
		MasterPublic: r.MasterPublic, ServerPublic: r.ServerPublic,
	}
	if r.Projection.Revision != 0 {
		d.Revision = r.Projection.Revision
		d.Active = &r.Projection.Active
		d.Confirmed = r.Confirmed
	}
	if r.InviteID != inviteID || !ID(r.Token, 1024) || r.ExpiresAtMs <= 0 || r.ExpiresAtMs > MaxNumber ||
		r.State == InviteStateExpired || !validInviteBinding(r.BoundOwner, r.BoundSubject, r.BoundClientPublic, r.ExistingMember) || !validInviteDecision(d) {
		return InviteDecision{}, fail("MEMBERSHIP_STORE_INVALID")
	}
	if r.BoundOwner != "" && r.DeviceID != "" && (r.Owner != r.BoundOwner || r.Peer != r.BoundClientPublic) {
		return InviteDecision{}, fail("MEMBERSHIP_STORE_INVALID")
	}
	return d, nil
}

func (rows InvitationRecords) Decisions(tailnetID, after string, nowMs int64) (json.RawMessage, error) {
	if !ID(tailnetID, 1024) || (after != "" && !ID(after, 128)) {
		return nil, fail("BAD_REQUEST")
	}
	ids := make([]string, 0, len(rows))
	for id := range rows {
		if id > after {
			ids = append(ids, id)
		}
	}
	sort.Strings(ids)

	page := InviteDecisionsResult{Decisions: []InviteDecision{}}
	withoutCursor := len(marshal(page)) - len(marshal(page.Next))
	for i, id := range ids {
		if i == MaxDecisionsPage {
			break
		}
		record := rows[id]
		row, err := record.decision(tailnetID, id)
		if err != nil {
			return nil, err
		}
		if record.expired(nowMs) {
			row.State = InviteStateExpired
		}
		next := ""
		if i+1 < len(ids) {
			next = id
		}
		withoutCursor += len(marshal(row))
		if i > 0 {
			withoutCursor++
		}
		if withoutCursor+len(marshal(next)) > maxResultBytes {
			if i == 0 {
				return nil, fail("MEMBERSHIP_LIMIT_EXCEEDED")
			}
			break
		}
		page.Decisions = append(page.Decisions, row)
		page.Next = next
	}
	return bounded(page)
}

// ApplyRoster installs one complete authority snapshot. The lease uses the
// request start, never response time, and is deliberately absent from disk.
func (m *Manager) ApplyRoster(r Roster, start time.Time) error {
	m.mu.Lock()
	err := m.applyRosterLocked(r, start)
	hook := m.changed
	m.mu.Unlock()
	if err == nil && hook != nil {
		hook(r.TailnetID, r.Revision, "")
	}
	return err
}
func (m *Manager) applyRosterLocked(r Roster, start time.Time) error {
	old := m.store.Tailnets[r.TailnetID]
	if old == nil {
		return fail("MEMBERSHIP_NOT_INITIALIZED")
	}
	pin := slices.IndexFunc(old.pins(), func(p Authority) bool { return m.sameAuthority(p, r.Authority) })
	if pin < 0 {
		return fail("AUTHORITY_PIN_MISMATCH")
	}
	if r.Revision < old.Revision {
		return fail("ROSTER_ROLLBACK")
	}
	if r.LeaseSeconds != 300 || len(r.Members) > 1024 || r.Revision == 0 {
		return fail("MEMBERSHIP_LIMIT_EXCEEDED")
	}
	next := cloneStore(m.store)
	tn := next.Tailnets[r.TailnetID]
	tn.Revision = r.Revision
	if !isAuthority(old.Authority, m.self) {
		tn.Authority = old.pins()[pin]
	}
	tn.Members = map[string]Member{}
	for _, row := range r.Members {
		if previous, ok := old.Members[row.DeviceID]; ok && (previous.Owner != row.Owner || previous.MasterPublic != row.MasterPublic || previous.ServerPublic != row.ServerPublic) {
			return fail("MEMBER_CONFLICT")
		}
		if _, ok := tn.Members[row.DeviceID]; ok {
			return fail("MEMBER_CONFLICT")
		}
		tn.Members[row.DeviceID] = row
	}
	for device := range old.Members {
		if _, ok := tn.Members[device]; !ok {
			return fail("ROSTER_ROLLBACK")
		}
	}
	if r.Revision == old.Revision && string(marshal(members(tn))) != string(marshal(members(old))) {
		return fail("ROSTER_ROLLBACK")
	}
	tn.Closed = r.Closed
	tn.ClosedAtMs = r.ClosedAtMs
	if err := m.commit(next); err != nil {
		return err
	}
	close(m.rosterApplied)
	m.rosterApplied = make(chan struct{})
	if tn.Closed {
		delete(m.leases, r.TailnetID)
		delete(m.codes, r.TailnetID)
		return nil
	}
	m.leases[r.TailnetID] = start.Add(Lease)
	m.roster.Renewed(r.TailnetID, tn.Authority.DeviceID)
	if old := m.timers[r.TailnetID]; old != nil {
		old.Stop()
	}
	m.timers[r.TailnetID] = time.AfterFunc(time.Until(start.Add(Lease)), m.Expire)
	delete(m.codes, r.TailnetID)
	return nil
}

type AuthoritySetParams struct {
	TailnetID string   `json:"tailnetId"`
	DeviceIDs []string `json:"deviceIds"`
}

func (tn *storedTailnet[I]) authorityIDs() []string {
	if len(tn.AuthorityDeviceIDs) == 0 {
		return []string{tn.Authority.DeviceID}
	}
	return tn.AuthorityDeviceIDs
}

func (tn *storedTailnet[I]) pins() []Authority {
	pins := []Authority{tn.Authority}
	for _, id := range tn.authorityIDs() {
		if id == tn.Authority.DeviceID {
			continue
		}
		row := tn.Members[id]
		if row.State == "active" {
			pins = append(pins, Authority{row.Owner, row.DeviceID, row.MasterPublic, row.ServerPublic, row.Address, tn.Authority.ControlPort})
		}
	}
	return pins
}

func (m *Manager) setAuthorities(p AuthoritySetParams) (json.RawMessage, error) {
	m.mu.Lock()
	var notify Changed
	var revision uint64
	code := ""
	defer func() {
		m.mu.Unlock()
		if notify != nil {
			notify(p.TailnetID, revision, code)
		}
	}()
	if m.closed || m.poisoned {
		return nil, fail("MEMBERSHIP_STORE_INVALID")
	}
	tn := m.store.Tailnets[p.TailnetID]
	if tn == nil {
		return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
	}
	if tn.Closed || m.suspended[p.TailnetID] {
		return nil, fail("MEMBER_REVOKED")
	}
	if len(p.DeviceIDs) == 0 {
		return nil, fail("LAST_AUTHORITY_REFUSED")
	}
	next := cloneStore(m.store)
	dest := next.Tailnets[p.TailnetID]
	link := m.syncLink(p.TailnetID)
	merging := link != nil && link.member.DeviceID != "" && (len(link.snapshot.Members) > 0 || slices.Contains(p.DeviceIDs, link.member.DeviceID))
	if merging {
		if err := m.mergeReplica(dest, link); err != nil {
			return nil, err
		}
	}
	sort.Strings(p.DeviceIDs)
	if !merging && isAuthority(tn.Authority, m.self) && slices.Contains(p.DeviceIDs, m.self.DeviceID) {
		if err := m.fillAuthorityGap(dest, p.DeviceIDs); err != nil {
			return nil, err
		}
	}
	preferred := p.DeviceIDs[0]
	for i, id := range p.DeviceIDs {
		if i > 0 && p.DeviceIDs[i-1] == id {
			return nil, fail("BAD_REQUEST")
		}
		row, ok := dest.Members[id]
		if !ok || row.State != "active" || !address(row.Address, row.ServerPublic, false) {
			return nil, fail("DEVICE_NOT_FOUND")
		}
		if id == m.self.DeviceID || (id == tn.Authority.DeviceID && preferred != m.self.DeviceID) {
			preferred = id
		}
	}
	if merging || !reflect.DeepEqual(p.DeviceIDs, tn.authorityIDs()) || preferred != tn.Authority.DeviceID {
		dest.AuthorityDeviceIDs = p.DeviceIDs
		row := dest.Members[preferred]
		dest.Authority = Authority{row.Owner, row.DeviceID, row.MasterPublic, row.ServerPublic, row.Address, tn.Authority.ControlPort}
		err := m.validate(next)
		if err == nil && m.roster.Reassign(p.TailnetID, tn.authorityIDs(), p.DeviceIDs) != nil {
			err = fail("MEMBERSHIP_STORE_INVALID")
		}
		if err == nil {
			err = m.commit(next)
		}
		if err != nil {
			notify, revision, code = m.changed, tn.Revision, Code(err)
			return nil, err
		}
		if merging {
			delete(m.replicaLinks, p.TailnetID)
		}
		notify, revision = m.changed, dest.Revision
		if isAuthority(tn.Authority, m.self) != isAuthority(dest.Authority, m.self) {
			delete(m.leases, p.TailnetID)
			delete(m.codes, p.TailnetID)
			if timer := m.timers[p.TailnetID]; timer != nil {
				timer.Stop()
			}
		}
	}
	delete(m.gaps, p.TailnetID)
	return bounded(p)
}

type replicaAllow struct {
	TailnetID string `json:"tailnetId"`
	Owner     string `json:"owner"`
	Peer      string `json:"peer"`
}

type replicaOffer struct {
	TailnetID string    `json:"tailnetId"`
	Authority Authority `json:"authority"`
}

type replicaSnapshot struct {
	TailnetID string   `json:"tailnetId"`
	Members   []Member `json:"members"`
	Revision  uint64   `json:"revision"`
}

type replicaReply struct {
	TailnetID string `json:"tailnetId"`
	Peer      string `json:"peer"`
}

type replicaLink struct {
	until    time.Time
	owner    string
	peer     string
	member   Member
	snapshot replicaSnapshot
}

func (m *Manager) syncLink(id string) *replicaLink {
	link := m.replicaLinks[id]
	tn := m.store.Tailnets[id]
	if link == nil || m.closed || m.poisoned || m.suspended[id] || tn == nil || tn.Closed || !time.Now().Before(link.until) {
		return nil
	}
	return link
}

func (m *Manager) setSyncLink(id string, link *replicaLink) {
	if m.replicaLinks == nil {
		m.replicaLinks = map[string]*replicaLink{}
	}
	link.until = time.Now().Add(Lease)
	m.replicaLinks[id] = link
	time.AfterFunc(Lease, m.Expire)
}

func (m *Manager) AllowsSync(peer, address string) bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	for id := range m.replicaLinks {
		if link := m.syncLink(id); link != nil && link.member.DeviceID != "" {
			if peer != "" && link.peer == peer || address != "" && link.member.Address == address {
				return true
			}
		}
	}
	return false
}

func (m *Manager) allowReplica(p replicaAllow) (json.RawMessage, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	tn := m.store.Tailnets[p.TailnetID]
	if m.closed || m.poisoned || tn == nil || tn.Closed || !isAuthority(tn.Authority, m.self) || !public(p.Peer) || !ID(p.Owner, 1024) {
		return nil, fail("AUTHORITY_REQUIRED")
	}
	if link := m.syncLink(p.TailnetID); link != nil && link.member.DeviceID != "" {
		return nil, fail("OPERATION_CONFLICT")
	}
	m.setSyncLink(p.TailnetID, &replicaLink{owner: p.Owner, peer: p.Peer})
	return bounded(tn.Authority)
}

func (m *Manager) acceptReplica(r Request, peer string) (json.RawMessage, error) {
	var p replicaSnapshot
	if Decode(r.Params, &p) != nil || p.Revision == 0 || p.Revision >= MaxNumber-1 || len(p.Members) > 1023 {
		return nil, fail("BAD_REQUEST")
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	link := m.syncLink(p.TailnetID)
	if link == nil || link.peer != peer || r.Sender.Owner != link.owner || m.derive == nil {
		return nil, fail("MEMBER_CONFLICT")
	}
	for _, row := range p.Members {
		if row.State == "active" && sameIdentity(row, *r.Sender) && address(row.Address, row.ServerPublic, false) {
			derived, err := m.derive(row.ServerPublic)
			if err != nil {
				return nil, err
			}
			if row.ClientPublicByServer == nil {
				return nil, fail("BAD_REQUEST")
			}
			row.ClientPublicByServer[m.self.ServerPublic] = peer
			link.member = row
			link.snapshot = p
			return bounded(replicaReply{p.TailnetID, derived})
		}
	}
	return nil, fail("MEMBER_UNKNOWN")
}

func (m *Manager) offerReplica(ctx context.Context, r Request) (json.RawMessage, error) {
	var p replicaOffer
	if Decode(r.Params, &p) != nil || !validAuthority(p.Authority) {
		return nil, fail("BAD_REQUEST")
	}
	m.mu.Lock()
	tn := m.store.Tailnets[p.TailnetID]
	if m.closed || m.poisoned || tn == nil || tn.Closed || m.suspended[p.TailnetID] || tn.Members[m.self.DeviceID].State != "active" || !sameIdentity(tn.Members[m.self.DeviceID], m.self) {
		m.mu.Unlock()
		return nil, fail("MEMBER_UNKNOWN")
	}
	snapshot := replicaSnapshot{p.TailnetID, members(tn), tn.Revision}
	r.Params = marshal(snapshot)
	self := m.self
	m.mu.Unlock()
	data, err := m.exchange(ctx, p.Authority, r, self)
	if err != nil {
		return nil, err
	}
	var reply replicaReply
	if Decode(data, &reply) != nil || reply.TailnetID != p.TailnetID || !public(reply.Peer) {
		return nil, fail("MEMBER_CONFLICT")
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.closed || m.store.Tailnets[p.TailnetID] == nil || m.store.Tailnets[p.TailnetID].Revision != snapshot.Revision || m.store.Tailnets[p.TailnetID].Closed {
		return nil, fail("REVISION_CONFLICT")
	}
	a := p.Authority
	member := Member{Owner: a.Owner, DeviceID: a.DeviceID, MasterPublic: a.MasterPublic, ServerPublic: a.ServerPublic, Address: a.Address, State: "active", Revision: tn.Revision + 1, ClientPublicByServer: map[string]string{self.ServerPublic: reply.Peer}}
	m.setSyncLink(p.TailnetID, &replicaLink{owner: a.Owner, peer: reply.Peer, member: member})
	return data, nil
}

func (m *Manager) mergeReplica(tn *Tailnet, link *replicaLink) error {
	if m.derive == nil || tn.Revision >= MaxNumber-1 {
		return fail("MEMBER_CONFLICT")
	}
	tn.Revision = max(tn.Revision+1, link.snapshot.Revision+2)
	if len(link.snapshot.Members) > 0 {
		if len(tn.Members) != 1 || !isAuthority(tn.Authority, m.self) {
			return fail("MEMBER_CONFLICT")
		}
		for _, row := range link.snapshot.Members {
			if _, ok := tn.Members[row.DeviceID]; ok {
				return fail("MEMBER_CONFLICT")
			}
			tn.Members[row.DeviceID] = row
		}
	} else {
		if row, exists := tn.Members[link.member.DeviceID]; exists && (row.State != "active" || row.MasterPublic != link.member.MasterPublic || row.ServerPublic != link.member.ServerPublic || row.Owner != link.member.Owner) {
			return fail("MEMBER_CONFLICT")
		}
		tn.Members[link.member.DeviceID] = link.member
	}
	local := tn.Members[m.self.DeviceID]
	for _, member := range tn.Members {
		if member.State != "active" {
			continue
		}
		derived, err := m.derive(member.ServerPublic)
		if err != nil {
			return err
		}
		local.ClientPublicByServer[member.ServerPublic] = derived
	}
	local.Revision = tn.Revision
	tn.Members[local.DeviceID] = local
	return nil
}

func (m *Manager) fillAuthorityGap(dest *Tailnet, ids []string) error {
	id := dest.TailnetID
	gap := m.gaps[id]
	if gap != nil && (gap.revision != dest.Revision || !slices.Equal(gap.desired, ids)) {
		delete(m.gaps, id)
		gap = nil
	}
	missing := false
	for _, device := range ids {
		if _, ok := dest.Members[device]; !ok {
			missing = true
			if gap == nil {
				if m.gaps == nil {
					m.gaps = make(map[string]*authorityGap)
				}
				m.gaps[id] = &authorityGap{revision: dest.Revision, desired: slices.Clone(ids)}
				return fail("DEVICE_NOT_FOUND")
			}
			if _, ok := gap.rows[device]; !ok {
				return fail("DEVICE_NOT_FOUND")
			}
		}
	}
	if !missing {
		return nil
	}
	if m.derive == nil || dest.Revision >= MaxNumber-1 {
		return fail("MEMBER_CONFLICT")
	}
	dest.Revision++
	local := dest.Members[m.self.DeviceID]
	for device, row := range gap.rows {
		derived, err := m.derive(row.ServerPublic)
		if err != nil {
			return err
		}
		local.ClientPublicByServer[row.ServerPublic] = derived
		row.Revision = dest.Revision
		dest.Members[device] = row
	}
	local.Revision = dest.Revision
	dest.Members[m.self.DeviceID] = local
	return nil
}

func (m *Manager) stageAuthorityRows(id string, gap *authorityGap, pin Authority, snapshot Roster) {
	if snapshot.TailnetID != id || !m.sameAuthority(snapshot.Authority, pin) || snapshot.Closed || snapshot.Revision == 0 || len(snapshot.Members) > 1024 {
		return
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	tn := m.store.Tailnets[id]
	if tn == nil || m.gaps[id] != gap || tn.Revision != gap.revision || !m.valid(tn, time.Now()) || !slices.Contains(tn.pins(), pin) {
		return
	}
	rows := make(map[string]Member)
	for _, row := range snapshot.Members {
		if _, exists := tn.Members[row.DeviceID]; exists || !slices.Contains(gap.desired, row.DeviceID) {
			continue
		}
		if _, dup := rows[row.DeviceID]; dup || row.State != "active" || row.Revision == 0 || row.Revision > snapshot.Revision ||
			!address(row.Address, row.ServerPublic, false) || !public(row.ClientPublicByServer[m.self.ServerPublic]) {
			return
		}
		rows[row.DeviceID] = row
	}
	for _, device := range gap.desired {
		if _, ok := tn.Members[device]; !ok && rows[device].DeviceID == "" {
			return
		}
	}
	gap.rows = rows
}

func (m *Manager) refreshAuthorityPeers(ctx context.Context, id string) {
	m.mu.Lock()
	tn := m.store.Tailnets[id]
	if tn == nil || !isAuthority(tn.Authority, m.self) || !m.valid(tn, time.Now()) || len(tn.authorityIDs()) < 2 || m.dial == nil {
		m.mu.Unlock()
		return
	}
	gap := m.gaps[id]
	self := m.self
	local := tn.Members[self.DeviceID]
	pins := tn.pins()
	if m.announced == nil {
		m.announced = make(map[string]map[string]uint64)
	}
	if m.announced[id] == nil {
		m.announced[id] = make(map[string]uint64)
	}
	sent := m.announced[id]
	m.mu.Unlock()

	ctx, cancel := context.WithTimeout(ctx, Timeout)
	defer cancel()
	for _, pin := range pins {
		if ctx.Err() != nil {
			return
		}
		if pin.DeviceID == self.DeviceID {
			continue
		}
		attempt, stop := context.WithTimeout(ctx, Timeout/time.Duration(len(pins)-1))
		if gap != nil && slices.Contains(gap.desired, pin.DeviceID) {
			request := Request{Op: "roster-fetch", RequestID: randomToken(), Params: marshal(FetchParams{id})}
			data, err := m.exchange(attempt, pin, request, self)
			var snapshot Roster
			if err == nil && Decode(data, &snapshot) == nil {
				m.stageAuthorityRows(id, gap, pin, snapshot)
			}
		}
		if sent[pin.ServerPublic] != local.Revision && local.ClientPublicByServer[pin.ServerPublic] != "" {
			params := AnnounceParams{randomToken(), id, local.Address, local.ClientPublicByServer}
			request := Request{Op: "member-announce", RequestID: randomToken(), Params: marshal(params)}
			if _, err := m.exchange(attempt, pin, request, self); err == nil {
				sent[pin.ServerPublic] = local.Revision
			}
		}
		stop()
	}
}
func (m *DecisionStore) Project(r Request) (json.RawMessage, error) {
	parsed, err := Parse(marshal(r), false)
	if err != nil || (parsed.Op != projectOp && parsed.Op != invalidateOp) {
		return nil, fail("BAD_REQUEST")
	}
	var p ProjectionParams
	json.Unmarshal(parsed.Params, &p)
	m.mu.Lock()
	defer m.mu.Unlock()
	receipt, err := m.prepareLocked(parsed.Op, p.TailnetID, p.OperationID, p)
	if err != nil || receipt.Result != nil {
		return receipt.Result, err
	}
	next := cloneStore(m.store)
	tn := next.Tailnets[p.TailnetID]
	row, ok := tn.Invites[p.InviteID]
	if !ok || row.SpaceID != p.SpaceID || row.Generation != p.Generation || row.BoundOwner != "" || row.ExistingMember || row.Projection.Revision != p.Expected || p.Expected >= MaxNumber {
		return nil, fail("INVITE_INVALID")
	}
	if parsed.Op == projectOp {
		if row.State != InviteStateIssued || row.Projection.Active || row.expired(time.Now().UnixMilli()) || row.Projection.Digest != "" && (row.Projection.Digest != p.Digest || row.Projection.ACL != p.ACL) {
			return nil, fail("INVITE_INVALID")
		}
		row.Projection = Projection{p.Name, p.ACL, p.Digest, p.Expected + 1, true}
	} else {
		row.Projection.Active = false
		row.Projection.Revision++
	}
	tn.Invites[p.InviteID] = row
	out := ProjectionResult{p.TailnetID, p.SpaceID, p.InviteID, p.Generation, row.Projection.Revision, row.Projection.Active}
	if err = m.commitInvitationLocked(next, receipt, out); err != nil {
		return nil, err
	}
	if m.enabled == nil {
		m.enabled = make(map[string]uint64)
	}
	m.enabled[row.Generation] = row.Projection.Revision
	return marshal(out), nil
}

func (m *Manager) retryRosterLocked(id string, err error) {
	retry := m.retries[id]
	if m.codes[id] == "" {
		retry = rosterRetry{}
	}
	var e *Error
	unanswered := errors.As(err, &e) && !e.Remote && e.Value == "AUTHORITY_UNREACHABLE"
	if unanswered && retry.tries < len(rosterRetryDelays) {
		retry = rosterRetry{retry.tries + 1, time.Now().Add(rosterRetryDelays[retry.tries])}
	} else {
		retry = rosterRetry{tries: len(rosterRetryDelays) + 1}
	}
	if m.retries == nil {
		m.retries = make(map[string]rosterRetry)
	}
	m.retries[id] = retry
}
