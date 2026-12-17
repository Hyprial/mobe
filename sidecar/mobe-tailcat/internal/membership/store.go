package membership

import (
	"bytes"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"sort"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/privatefs"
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

func Open(path string, self Sender, derive Derive, dial Dial) (*Manager, error) {
	m := &Manager{derive: derive, dial: dial, leases: map[string]time.Time{}, codes: map[string]string{}, expanded: map[string]AnnounceParams{}, suspended: map[string]bool{}}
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
	return m, nil
}
func decodeStore(data []byte, s any) error {
	d := json.NewDecoder(bytes.NewReader(data))
	d.UseNumber()
	if err := uniqueValue(d); err != nil {
		return err
	}
	if _, err := d.Token(); err != io.EOF {
		return fail("MEMBERSHIP_STORE_INVALID")
	}
	d = json.NewDecoder(bytes.NewReader(data))
	d.DisallowUnknownFields()
	if err := d.Decode(s); err != nil {
		return err
	}
	return required(data, reflect.TypeOf(s))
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
func (m *Manager) valid(tn *Tailnet, now time.Time) bool {
	local, ok := tn.Members[m.self.DeviceID]
	return !m.closed && !m.poisoned && !m.suspended[tn.TailnetID] && ok && local.State == "active" && sameIdentity(local, m.self) && (isAuthority(tn.Authority, m.self) || now.Before(m.leases[tn.TailnetID]))
}
func (m *Manager) admitsLocked(public string) bool {
	for _, tn := range m.store.Tailnets {
		if !m.valid(tn, time.Now()) {
			continue
		}
		for _, row := range tn.Members {
			if row.State == "active" && row.ClientPublicByServer[m.self.ServerPublic] == public {
				return true
			}
		}
	}
	return false
}
func (m *Manager) Admits(public string) bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	return !m.closed && m.admitsLocked(public)
}
func (m *Manager) AllowsAddress(addr string) bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.closed {
		return false
	}
	for _, tn := range m.store.Tailnets {
		if !m.valid(tn, time.Now()) {
			continue
		}
		for _, row := range tn.Members {
			if row.State == "active" && row.Address != "" && row.Address == addr {
				return true
			}
		}
	}
	return false
}
func (m *Manager) readinessLocked() Readiness {
	r := Readiness{Sidecar: !m.closed, Control: !m.closed}
	for _, tn := range m.store.Tailnets {
		if m.valid(tn, time.Now()) {
			r.Member = true
		}
	}
	return r
}
func (m *Manager) Readiness() Readiness { m.mu.Lock(); defer m.mu.Unlock(); return m.readinessLocked() }
func (m *Manager) statusLocked(id string) (Status, error) {
	out := Status{Readiness: m.readinessLocked(), Tailnets: []TailnetStatus{}}
	if id != "" && m.store.Tailnets[id] == nil {
		return out, fail("MEMBERSHIP_NOT_INITIALIZED")
	}
	for key, tn := range m.store.Tailnets {
		if id != "" && id != key {
			continue
		}
		s := TailnetStatus{TailnetID: key, Role: "member", Revision: tn.Revision, AuthorityDeviceID: tn.Authority.DeviceID, AuthorityDeviceIDs: tn.authorityIDs(), MemberReady: m.valid(tn, time.Now()), Closed: tn.Closed, Members: members(tn)}
		if isAuthority(tn.Authority, m.self) {
			s.Role = "authority"
		} else {
			n := int(time.Until(m.leases[key]).Seconds())
			if n < 0 {
				n = 0
			}
			if n > 300 {
				n = 300
			}
			s.LeaseRemainingSeconds = &n
		}
		for _, r := range tn.Members {
			if r.State == "active" {
				s.ActiveCount++
			} else {
				s.TombstoneCount++
			}
		}
		code := m.codes[key]
		if !s.MemberReady {
			r, ok := tn.Members[m.self.DeviceID]
			if ok && r.State == "tombstone" {
				code = "MEMBER_REVOKED"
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
	if !slices.Contains(old.pins(), r.Authority) {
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
		tn.Authority = r.Authority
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
	if tn.Closed {
		delete(m.leases, r.TailnetID)
		delete(m.codes, r.TailnetID)
		return nil
	}
	m.leases[r.TailnetID] = start.Add(Lease)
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
	defer func() {
		m.mu.Unlock()
		if notify != nil {
			notify(p.TailnetID, revision, "")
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
	sort.Strings(p.DeviceIDs)
	preferred := p.DeviceIDs[0]
	for i, id := range p.DeviceIDs {
		if i > 0 && p.DeviceIDs[i-1] == id {
			return nil, fail("BAD_REQUEST")
		}
		row, ok := tn.Members[id]
		if !ok || row.State != "active" || !address(row.Address, row.ServerPublic, false) {
			return nil, fail("DEVICE_NOT_FOUND")
		}
		if id == m.self.DeviceID || (id == tn.Authority.DeviceID && preferred != m.self.DeviceID) {
			preferred = id
		}
	}
	if !reflect.DeepEqual(p.DeviceIDs, tn.authorityIDs()) || preferred != tn.Authority.DeviceID {
		next := cloneStore(m.store)
		dest := next.Tailnets[p.TailnetID]
		dest.AuthorityDeviceIDs = p.DeviceIDs
		row := dest.Members[preferred]
		dest.Authority = Authority{row.Owner, row.DeviceID, row.MasterPublic, row.ServerPublic, row.Address, tn.Authority.ControlPort}
		if err := m.commit(next); err != nil {
			return nil, err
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
	return bounded(p)
}
