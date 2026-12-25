// Package rosterexchange keeps the signed device list of each organization beside the
// membership store, passes it between devices, and remembers which connection keys
// were proved. Contract: contract/org-network/signed-roster.md and
// contract/sidecar-tailcat/signed-roster-v1.md.
//
// An organization is in the store only after the local daemon submitted something for it.
// Without that this package dials nobody for it and recognizes no key.
//
// Unlike the signing key file, a damaged file is an error and never an empty list: an
// empty list would forget removals. The file is then left as it is and every use fails.
// All rows in the file have to pass the same check as received rows.
//
// Every change goes through update. It deletes each proved key whose row is no longer
// active or has another join or other long-term keys, and reports the deleted keys so
// that the caller can close their connections. It compares the list before and after the
// whole edit, so rows that are replaced by equal ones keep their connections. A proof is
// compared as a whole record: a device that joined again loses its earlier connections
// even when it proves the same key. A list value is never changed in place.
//
// Only the local daemon makes a list. An update for a peer names its session and is
// refused when that no longer fits; see session.go.
//
// After a failed write the file may hold the old content or the new one, so it is read
// again and used as it is. When that fails the file counts as damaged. Either way the
// connections whose proof is gone are reported.
//
// drop deletes the list of an organization that this device leaves. The membership store
// calls it before it forgets the organization, so that a crash in between costs a list,
// which arrives again, and never leaves one behind. When it fails, the organization stays
// with its list. It is called again before the organization is created or joined anew.
//
// A list that has to go and cannot be deleted is stale: it is not used, reading the file
// again leaves it out, and every later write drops it. clean marks lists so at a start,
// when their organizations are already gone, and drop does when the file is damaged.
// While the file is damaged nobody knows what is in it, so an organization can be left
// but neither created nor joined. tidy tries both once a minute: it reads a damaged file
// again, and writes when something is stale. A list that was forgotten while the file was
// damaged comes back when the file is whole again only after a restart. It is not used,
// because its organization is gone; the next start removes it, and so does drop before
// the organization is created or joined again.
//
// release takes the signing key away before the managing device is pinned again. It
// always writes and always begins a new gen, even when there was no key: an exchange
// that is just fetching the first key from the earlier managing device then no longer
// fits. After a crash between the release and the new pin the earlier device is still
// pinned and its key is fetched again.
//
// source names the managing device whose key signer is. reassign compares it with the
// managing devices of the organization and does what release does when that device is no
// longer one of them, whoever is pinned: a key that arrived through another managing
// device ends with the device that it belongs to. A file from before source was stored
// does not say it. Then the only managing device before the change was the source, because
// a key was only taken while there was one; with several, any removed device might have
// been it, so the key goes. A change that only adds devices keeps the key and never fails
// because of a damaged file.
//
// turns counts every drop, release and change of the managing devices, also one that found
// nothing or failed, and never goes back. It is for the local daemon, whose submission has
// no session: put notes turns first, then asks for the organization, and writes only when
// turns is still the same.
// This holds because the membership store counts and stores its change without giving up
// its lock in between, and needs the same lock to answer for the organization. Whoever
// noted the new number therefore gets the new answer. Asked in the other order, an old
// answer could be paired with the new number.
package rosterexchange

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"hash"
	"maps"
	"net"
	"os"
	"reflect"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/privatefs"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/redeemproof"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/signedroster"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/strictjson"
)

const (
	schemaVersion = 1
)

type Error string

func (e Error) Error() string { return string(e) }

const (
	errRequest   = Error("BAD_REQUEST")
	errOrg       = Error("MEMBERSHIP_NOT_INITIALIZED")
	errStore     = Error("MEMBERSHIP_STORE_INVALID")
	errAuthority = Error("AUTHORITY_REQUIRED")
	errSigner    = Error("ROSTER_SIGNER_CONFLICT")
	errRefused   = Error("ROSTER_REFUSED")
)

type Row struct {
	Raw       []byte `json:"raw"`
	Signature []byte `json:"signature"`
}

func (r Row) equal(other Row) bool {
	return bytes.Equal(r.Raw, other.Raw) && bytes.Equal(r.Signature, other.Signature)
}

func rowOf(r signedroster.Row) Row { return Row(r.Signed()) }

func signed(rows []Row) []signedroster.Signed {
	out := make([]signedroster.Signed, len(rows))
	for i, row := range rows {
		out[i] = signedroster.Signed(row)
	}
	return out
}

type proven struct {
	Device           string `json:"deviceId"`
	Join             uint64 `json:"join"`
	MasterPublic     string `json:"masterPublic"`
	ServerPublic     string `json:"serverPublic"`
	ConnectionPublic string `json:"connectionPublic"`
}

type list struct {
	signer  string
	source  string
	older   []string
	changes []Row
	offered string
	rows    signedroster.List
	proven  map[string]proven
	gen     uint64

	confirmed []confirmed
	voided    []Row
	reported  []Row
	self      string
	managers  []string
}

func (l list) fits(p proven) bool {
	row, ok := l.rows.Row(p.Device)
	if !ok {
		return false
	}
	f := row.Fields()
	return f.State == signedroster.StateActive && f.Join == p.Join && *f.MasterPublic == p.MasterPublic && *f.ServerPublic == p.ServerPublic
}

func (l list) recognizes(device, connection string) bool {
	p, ok := l.proven[device]
	return ok && p.ConnectionPublic == connection
}

func (l list) digest() string { return digestOf(l.save().Rows) }

func digestOf(rows []Row) string {
	s := newSum()
	s.add(rows)
	return s.text()
}

type sum struct{ hash.Hash }

func newSum() sum { return sum{sha256.New()} }

func (s sum) add(rows []Row) {
	for _, row := range rows {
		for _, part := range [][]byte{row.Raw, row.Signature} {
			s.Write(binary.BigEndian.AppendUint32(nil, uint32(len(part))))
			s.Write(part)
		}
	}
}

func (s sum) text() string { return hex.EncodeToString(s.Sum(nil)) }

type savedList struct {
	Signer  *string  `json:"signer"`
	Source  string   `json:"source,omitempty"`
	Older   []string `json:"older"`
	Changes []Row    `json:"changes"`
	Offered *string  `json:"offered"`
	Rows    []Row    `json:"rows"`
	Proven  []proven `json:"proven"`
	Voided  []Row    `json:"voided,omitempty"`

	Held     []Row `json:"held,omitempty"`
	Reported []Row `json:"reported,omitempty"`
}

type document struct {
	SchemaVersion int                  `json:"schemaVersion"`
	Tailnets      map[string]savedList `json:"tailnets"`
}

type store struct {
	mu       sync.Mutex
	path     string
	damaged  bool
	lists    map[string]list
	made     uint64
	turns    uint64
	stale    map[string]bool
	tried    time.Time
	sessions map[*session]bool
}

func load(path string) *store {
	s := &store{path: path, lists: map[string]list{}, stale: map[string]bool{}, sessions: map[*session]bool{}}
	s.damaged = !s.read()
	return s
}

func (s *store) read() bool {
	if _, err := os.Lstat(s.path); os.IsNotExist(err) {
		s.lists = map[string]list{}
		return true
	}
	if privatefs.File(s.path) != nil {
		return false
	}
	data, err := os.ReadFile(s.path)
	var doc document
	if err != nil || strictjson.Exact(data, &doc) != nil || doc.SchemaVersion != schemaVersion {
		return false
	}
	lists := map[string]list{}
	for org, saved := range doc.Tailnets {
		l, ok := saved.open(org)
		if !ok {
			return false
		}
		if s.stale[org] {
			continue
		}
		if l.gen = s.lists[org].gen; l.gen == 0 {
			l.gen = s.next()
		}
		lists[org] = l
	}
	s.lists = lists
	return true
}

func (s *store) next() uint64 {
	s.made++
	return s.made
}

func (l list) save() savedList {
	saved := savedList{Signer: optional(l.signer), Source: l.source, Older: append([]string{}, l.older...), Changes: l.declared(), Voided: l.voided,
		Offered: optional(l.offered), Rows: []Row{}, Proven: []proven{}, Reported: l.reported}
	for _, row := range l.rows.Rows() {
		saved.Rows = append(saved.Rows, Row(row))
	}
	for _, row := range l.rows.Held() {
		saved.Held = append(saved.Held, Row(row))
	}
	for _, device := range slices.Sorted(maps.Keys(l.proven)) {
		saved.Proven = append(saved.Proven, l.proven[device])
	}
	return saved
}

func (saved savedList) open(org string) (list, bool) {
	l := list{source: saved.Source, older: saved.Older, voided: saved.Voided, reported: saved.Reported, proven: map[string]proven{}}
	keys := slices.Clone(saved.Older)
	for text, key := range map[*string]*string{saved.Signer: &l.signer, saved.Offered: &l.offered} {
		if text != nil {
			*key = *text
			keys = append(keys, *text)
		}
	}
	if l.source != "" && (l.signer == "" || !validID(l.source, signedroster.MaxText)) {
		return list{}, false
	}
	links, others, err := declarations(saved.Changes, org)
	if err != nil || len(links) > 0 && links[len(links)-1].Signer != l.signer || len(others) > 0 && others[0].Previous != l.signer ||
		slices.ContainsFunc(keys, func(k string) bool { return !signedroster.ValidSigner(k) }) {
		return list{}, false
	}
	l.changes = saved.Changes[:len(links)]
	trusted := append(slices.Clone(l.older), l.signer)
	for i, c := range others {
		l.confirmed = append(l.confirmed, confirmed{c.Device, c.Signer, saved.Changes[len(links)+i]})
		trusted = append(trusted, c.Signer)
	}
	if slices.ContainsFunc(slices.Concat(l.voided, l.reported), func(r Row) bool { _, err := signedroster.Decode(r.Raw); return err != nil }) {
		return list{}, false
	}
	rows, refused := signedroster.NewList(org).Merge(signed(saved.Rows), trusted)
	if slices.ContainsFunc(refused, func(err error) bool { return err != nil }) || len(rows.Rows()) != len(saved.Rows) {
		return list{}, false
	}
	if l.rows, err = rows.Hold(signed(saved.Held)); err != nil || len(l.rows.Held()) != len(saved.Held) {
		return list{}, false
	}
	used := map[string]bool{}
	for _, p := range saved.Proven {
		if _, err := redeemproof.ParsePublic(p.ConnectionPublic); err != nil || used[p.ConnectionPublic] || !l.fits(p) {
			return list{}, false
		}
		used[p.ConnectionPublic], l.proven[p.Device] = true, p
	}
	return l, len(l.proven) == len(saved.Proven)
}

func (s *store) get(org string) (list, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	l, ok := s.lists[org]
	return l, ok
}

func (s *store) orgs() []string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return slices.Sorted(maps.Keys(s.lists))
}

type change struct {
	list    bool
	dropped []string
	ended   []net.Conn
}

func (s *store) update(org string, by *session, edit func(*list) error) (change, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.damaged {
		return change{}, errStore
	}
	before, known := s.lists[org]
	if by != nil && (!known || !by.fits(before)) {
		return change{}, errRefused
	}
	if !known {
		before = list{gen: s.next(), rows: signedroster.NewList(org)}
	}
	next := before
	next.proven = map[string]proven{}
	maps.Copy(next.proven, before.proven)
	if err := edit(&next); err != nil {
		return change{}, err
	}
	next.prune()
	maps.DeleteFunc(next.proven, func(_ string, p proven) bool { return !next.fits(p) })
	if known && reflect.DeepEqual(before.save(), next.save()) {
		return change{}, nil
	}
	lists := maps.Clone(s.lists)
	lists[org] = next
	out, err := s.commit(lists)
	out.list = err == nil && (!known || before.digest() != next.digest() || before.signer != next.signer || !slices.EqualFunc(before.confirmed, next.confirmed, func(a, b confirmed) bool { return a.row.equal(b.row) }))
	return out, err
}

func (s *store) commit(lists map[string]list) (change, error) {
	before := s.lists
	err := s.write(lists)
	if err == nil {
		s.lists = lists
		clear(s.stale)
	} else if !s.read() {
		s.damaged, s.lists = true, map[string]list{}
	}
	var out change
	for org, l := range before {
		for device, p := range l.proven {
			if s.lists[org].proven[device] != p {
				out.dropped = append(out.dropped, p.ConnectionPublic)
			}
		}
	}
	for session := range s.sessions {
		if !session.fits(s.lists[session.org]) {
			delete(s.sessions, session)
			out.ended = append(out.ended, session.conn)
		}
	}
	return out, err
}

func (s *store) write(lists map[string]list) error {
	doc := document{schemaVersion, map[string]savedList{}}
	for org, l := range lists {
		doc.Tailnets[org] = l.save()
	}
	data, err := json.Marshal(doc)
	if err != nil || privatefs.Write(s.path, data) != nil {
		return errStore
	}
	return nil
}

func (s *store) turn() uint64 {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.turns
}

func (s *store) drop(org string, again bool) (change, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.turns++
	if s.damaged && again {
		return change{}, errStore
	}
	if s.damaged {
		s.stale[org] = true
		return change{}, nil
	}
	if _, known := s.lists[org]; !known && !s.stale[org] {
		return change{}, nil
	}
	lists := maps.Clone(s.lists)
	delete(lists, org)
	return s.commit(lists)
}

func (s *store) clean(wanted func(org string) bool) (change, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	lists := maps.Clone(s.lists)
	for org := range s.lists {
		if !wanted(org) {
			s.stale[org] = true
			delete(lists, org)
		}
	}
	if len(s.stale) == 0 {
		return change{}, nil
	}
	s.tried = time.Now()
	return s.commit(lists)
}

func (s *store) tidy() change {
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.damaged && len(s.stale) == 0 || time.Since(s.tried) < interval {
		return change{}
	}
	s.tried = time.Now()
	if s.damaged {
		s.damaged = !s.read()
	}
	if s.damaged || len(s.stale) == 0 {
		return change{}
	}
	out, _ := s.commit(s.lists)
	return out
}

func (s *store) release(org string) (change, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.turns++
	if s.damaged {
		return change{}, errStore
	}
	l, known := s.lists[org]
	if !known && !s.stale[org] {
		return change{}, nil
	}
	lists := maps.Clone(s.lists)
	if known {
		l.release()
		l.prune()
		l.gen = s.next()
		lists[org] = l
	}
	return s.commit(lists)
}

func (s *store) reassign(org string, before, after []string) (change, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	l, known := s.lists[org]
	source := l.source
	if source == "" && l.signer != "" && len(before) == 1 {
		source = before[0]
	}
	lost := slices.ContainsFunc(before, func(device string) bool { return !slices.Contains(after, device) })
	if lost || len(before) != len(after) {
		s.turns++
	}
	if !lost && l.source == source {
		return change{}, nil
	}
	if s.damaged {
		return change{}, errStore
	}
	if !known && !s.stale[org] {
		return change{}, nil
	}
	lists := maps.Clone(s.lists)
	if known {
		l.source = source
		if lost {
			l.gen = s.next()
			if !slices.Contains(after, source) {
				l.release()
				l.prune()
			}
		}
		lists[org] = l
	}
	return s.commit(lists)
}

func (s *store) enter(session *session) (list, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	l, known := s.lists[session.org]
	session.gen = l.gen
	if !known || !session.fits(l) {
		return l, false
	}
	s.sessions[session] = true
	return l, true
}

func (s *store) leave(session *session) {
	s.mu.Lock()
	defer s.mu.Unlock()
	delete(s.sessions, session)
}

func (s *store) view(session *session) (list, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	l, known := s.lists[session.org]
	return l, known && session.fits(l)
}

func (s *store) unusable() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.damaged
}

func validID(s string, limit int) bool {
	return s != "" && len(s) <= limit && !strings.ContainsRune(s, '\ufffd')
}
