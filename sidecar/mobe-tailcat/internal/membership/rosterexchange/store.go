// Package rosterexchange keeps the signed device list of each organization beside the
// membership store, passes it between devices, and remembers which connection keys
// were proved. Contract: contract/org-network/signed-roster.md and
// contract/sidecar-tailcat/signed-roster-v1.md.
//
// An organization is in the store only after the local daemon submitted something for it.
// Without that this package dials nobody for it and recognizes no key.
//
// Unlike the signing key file, a damaged file is never an empty list: an empty list would
// forget removals.
// All rows in the file have to pass the same check as received rows.
//
// Every change goes through update. It deletes each proved key whose row is no longer
// active or has another join or other long-term keys, and reports the deleted keys so
// that the caller can close their connections. It compares the list before and after the
// whole edit, so rows that are replaced by equal ones keep their connections. A proof is
// compared as a whole record: a device that joined again loses its earlier connections
// even when it proves the same key. A list value is never changed in place.
// The first list of an organization counts as a change too: a removal in it ends the
// connections that were open without a list.
//
// Only the local daemon makes a list. An update for a peer names its session and is
// refused when that no longer fits; see session.go.
//
// The list is stored twice with the same content: first in the copy, then in the file. put
// writes both. Each write has a higher number, at least the time in milliseconds, and
// choose takes the content with the higher number as a whole. Rows of the two are not
// merged, because that would bring back an organization that was forgotten. While the two
// may differ, behind is set, and repair writes only the one that is worse, with the bytes
// of the other, before the next change. So they are never more than one change apart, and
// a stop between two writes loses nothing. A file from before the number gets one in a
// write that changes nothing else.
//
// Two different signing keys need a declaration that leads from one to the other. Without
// it, and when two contents have the same number or one has none, the organizations that
// differ are lost.
// A key that only one of the two has needs none: the higher number has either just got its
// first key from the managing device or just given the key up.
//
// One that is damaged or missing is replaced from the other. When neither can be used, a
// new list is begun in which every organization is lost, except those with this device as
// the only managing one: removals may have been known only from the list. A lost list has no
// key, so nothing but the whole list of the pinned managing device is taken into it, or of
// any other managing device when this is one, and until then no data connection is admitted.
// Taking the others off, until this is the only one, ends that as well. An organization
// that never had a list cannot be told apart then and is lost too. For a member, a pinned
// managing device that is too old for lists ends that.
// Damaged content is stored beside the file under a name made from its digest before
// anything is written. A file that is there as it should be, but whose reading fails, may be
// whole and newer than the other one. Then neither is used or written: both are read again
// after 1 second, then more slowly up to every 30, and the list counts as damaged until
// then. A file with another owner, mode or type is not going to change by itself. It is
// left alone in the same way when the other one cannot be used either, and otherwise it is
// moved aside and replaced. The code for the status says ROSTER_UNREADABLE when files could
// not be read for two minutes without a break, nothing before that, and ROSTER_DAMAGED when
// the content itself is of no use: only that one waits for the managing device.
//
// Known limits: while reading one of the two keeps failing, as on a broken disk, a member
// or one of several managing devices admits nobody, although the other one may be whole.
// When the machine stops between the two writes and the copy is damaged after that, the
// last change is gone and nothing tells.
// The same holds when somebody puts back an older file with the same key after the clock was
// set back. It arrives again with an exchange. When both files are gone, there was never a
// list as far as anybody can tell.
//
// After a failed write the two are read again and used as they are. When that fails the
// file counts as damaged. Either way the connections whose proof is gone are reported.
//
// refused says that the managing device itself refused this device. It is stored, so that a
// restart does not admit anybody again, and ends with the next member list from there. While
// it is not in the file, because a write failed or the file could not be read, the
// organization is in owed: reading the file again refuses it too, and tidy writes it. An
// organization without a list needs no file for that: a member is then admitted only by the
// lease, which is held in memory alone, so after a restart it is refused until the managing
// device answers.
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
// but neither created nor joined. tidy tries both: it reads a damaged file
// again, and once a minute writes when something is stale or behind. A list that was forgotten while the file was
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
	"errors"
	"hash"
	"maps"
	"net"
	"os"
	"reflect"
	"slices"
	"strconv"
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
	copySuffix    = ".copy"
	slowest       = 30 * time.Second
	patience      = 2 * time.Minute
)

var readFile = os.ReadFile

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
	lost    bool
	refused bool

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
	Lost    bool     `json:"lost,omitempty"`
	Refused bool     `json:"refused,omitempty"`

	Held     []Row `json:"held,omitempty"`
	Reported []Row `json:"reported,omitempty"`
}

type document struct {
	SchemaVersion int                  `json:"schemaVersion"`
	Number        uint64               `json:"number,omitempty"`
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
	owed     map[string]bool
	tried    time.Time
	since    time.Time
	wait     time.Duration
	number   uint64
	behind   bool
	kept     [][]byte
	unread   []string
	mend     map[string][]byte
	sessions map[*session]bool
}

func empty(path string) *store {
	return &store{path: path, lists: map[string]list{}, stale: map[string]bool{}, owed: map[string]bool{}, sessions: map[*session]bool{}}
}

func load(path string, joined ...string) *store {
	s := empty(path)
	s.damaged, s.since = !s.read(joined, true), time.Now()
	return s
}

type content struct {
	data    []byte
	missing bool
	later   bool
	number  uint64
	lists   map[string]list
}

func contentOf(path string) content {
	if _, err := os.Lstat(path); os.IsNotExist(err) {
		return content{missing: true}
	}
	if err := privatefs.File(path); err != nil {
		var failed *os.PathError
		return content{later: errors.As(err, &failed)}
	}
	data, err := readFile(path)
	if err != nil {
		return content{later: true}
	}
	c := content{data: append([]byte{}, data...)}
	var doc document
	if strictjson.Exact(data, &doc) != nil || doc.SchemaVersion != schemaVersion || doc.Number > signedroster.MaxNumber {
		return c
	}
	lists := map[string]list{}
	for org, saved := range doc.Tailnets {
		l, ok := saved.open(org)
		if !ok {
			return c
		}
		lists[org] = l
	}
	c.number, c.lists = doc.Number, lists
	return c
}

func (c content) damaged() bool { return !c.missing && c.data != nil && c.lists == nil }

func (l list) succeeds(signer, org string) bool {
	links, _ := signedroster.VerifyChanges(signed(l.changes), org)
	return slices.ContainsFunc(links, func(c signedroster.Change) bool { return c.Previous == signer })
}

func choose(a, b content) (map[string]list, bool) {
	if b.number > a.number {
		a, b = b, a
	}
	lists, sure := maps.Clone(a.lists), true
	unordered := a.number == b.number || b.number == 0
	for org := range b.lists {
		if _, known := lists[org]; !known && unordered {
			lists[org], sure = list{lost: true}, false
		}
	}
	for org, l := range a.lists {
		other, known := b.lists[org]
		if unordered && (!known || !reflect.DeepEqual(l.save(), other.save())) ||
			l.signer != "" && other.signer != "" && l.signer != other.signer && !l.succeeds(other.signer, org) {
			lists[org], sure = list{lost: true}, false
		}
	}
	return lists, sure
}

func (s *store) read(joined []string, start bool) bool {
	first, second := contentOf(s.path+copySuffix), contentOf(s.path)
	s.kept, s.unread = nil, nil
	for path, c := range map[string]content{s.path + copySuffix: first, s.path: second} {
		if c.damaged() {
			s.kept = append(s.kept, c.data)
		} else if !c.missing && c.data == nil {
			s.unread = append(s.unread, path)
		}
	}
	if first.later || second.later {
		return false
	}
	var chosen map[string]list
	s.mend = map[string][]byte{}
	switch {
	case first.lists != nil && second.lists != nil:
		sure := false
		if chosen, sure = choose(first, second); !sure {
			s.kept = [][]byte{first.data, second.data}
		} else if first.number >= second.number {
			s.mend[s.path] = first.data
		} else {
			s.mend[s.path+copySuffix] = second.data
		}
	case first.lists != nil:
		chosen, s.mend[s.path] = first.lists, first.data
	case second.lists != nil:
		chosen, s.mend[s.path+copySuffix] = second.lists, second.data
	case first.missing && second.missing:
		chosen = map[string]list{}
	case !start || len(s.unread) > 0:
		return false
	default:
		chosen = map[string]list{}
		for _, org := range joined {
			chosen[org] = list{lost: true}
		}
	}
	lists := map[string]list{}
	for org, l := range chosen {
		if s.stale[org] {
			continue
		}
		if l.lost {
			l.rows = signedroster.NewList(org)
		}
		if l.gen = s.lists[org].gen; l.gen == 0 || l.lost != s.lists[org].lost {
			l.gen = s.next()
		}
		l.refused = l.refused || s.owed[org]
		lists[org] = l
	}
	s.lists, s.number = lists, max(s.number, first.number, second.number)
	s.behind = !bytes.Equal(first.data, second.data) || len(s.kept) > 0 || s.number == 0 && !first.missing
	return true
}

func (s *store) next() uint64 {
	s.made++
	return s.made
}

func (l list) save() savedList {
	saved := savedList{Signer: optional(l.signer), Source: l.source, Older: append([]string{}, l.older...), Changes: l.declared(), Voided: l.voided,
		Offered: optional(l.offered), Rows: []Row{}, Proven: []proven{}, Reported: l.reported, Lost: l.lost, Refused: l.refused}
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
	l := list{source: saved.Source, older: saved.Older, voided: saved.Voided, reported: saved.Reported, proven: map[string]proven{}, lost: saved.Lost, refused: saved.Refused}
	if l.lost && saved.Signer != nil {
		return list{}, false
	}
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

func (s *store) look(org string) (l list, damaged bool, code string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	code = "ROSTER_DAMAGED"
	if s.damaged && len(s.unread) > 0 {
		code = ""
		if time.Since(s.since) >= patience {
			code = "ROSTER_UNREADABLE"
		}
	}
	return s.lists[org], s.damaged, code
}

func (s *store) orgs() []string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return slices.Sorted(maps.Keys(s.lists))
}

type change struct {
	list    bool
	dropped []string
	judge   []string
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
	next.lost = next.lost && next.signer == ""
	maps.DeleteFunc(next.proven, func(_ string, p proven) bool { return !next.fits(p) })
	if known && reflect.DeepEqual(before.save(), next.save()) {
		return change{}, nil
	}
	lists := maps.Clone(s.lists)
	lists[org] = next
	out, err := s.commit(lists)
	out.list = err == nil && (!known || before.digest() != next.digest() || !before.trusts(next))
	return out, err
}

func (s *store) commit(lists map[string]list) (change, error) {
	before := s.lists
	err := s.write(lists)
	if err == nil {
		s.lists = lists
		clear(s.stale)
		clear(s.owed)
	} else if !s.read(nil, false) {
		s.damaged, s.since, s.lists, s.wait = true, time.Now(), map[string]list{}, 0
	}
	return s.compare(before), err
}

func (s *store) compare(before map[string]list) change {
	var out change
	for org, l := range before {
		now := s.lists[org]
		judge := l.lost != now.lost || l.digest() != now.digest() || !l.trusts(now)
		for device, p := range l.proven {
			if now.proven[device] != p {
				judge = true
				out.dropped = append(out.dropped, p.ConnectionPublic)
			}
		}
		if judge {
			out.judge = append(out.judge, org)
		}
	}
	for org := range s.lists {
		if _, known := before[org]; !known {
			out.judge = append(out.judge, org)
		}
	}
	for session := range s.sessions {
		if !session.fits(s.lists[session.org]) {
			delete(s.sessions, session)
			out.ended = append(out.ended, session.conn)
		}
	}
	return out
}

func (s *store) write(lists map[string]list) error {
	if err := s.repair(); err != nil {
		return err
	}
	return s.put(lists)
}

func (s *store) repair() error {
	if !s.behind {
		return nil
	}
	for _, kept := range s.kept {
		sum := sha256.Sum256(kept)
		if privatefs.Write(s.path+".damaged-"+hex.EncodeToString(sum[:8]), kept) != nil {
			return errStore
		}
	}
	for _, path := range s.unread {
		_ = os.Rename(path, path+".damaged-"+strconv.FormatInt(time.Now().UnixNano(), 10))
	}
	for path, data := range s.mend {
		if privatefs.Write(path, data) != nil {
			return errStore
		}
	}
	if len(s.mend) == 0 || s.number == 0 {
		if err := s.put(s.lists); err != nil {
			return err
		}
	}
	s.behind, s.kept, s.unread, s.mend = false, nil, nil, nil
	return nil
}

func (s *store) put(lists map[string]list) error {
	number := max(s.number+1, uint64(time.Now().UnixMilli()))
	if number > signedroster.MaxNumber {
		return errStore
	}
	doc := document{schemaVersion, number, map[string]savedList{}}
	for org, l := range lists {
		doc.Tailnets[org] = l.save()
	}
	data, err := json.Marshal(doc)
	if err != nil {
		return errStore
	}
	s.number = number
	for _, path := range []string{s.path + copySuffix, s.path} {
		if privatefs.Write(path, data) != nil {
			return errStore
		}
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
	if _, known := s.lists[org]; !known && !s.stale[org] && !s.behind {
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
	if s.damaged {
		return change{}, nil
	}
	s.tried = time.Now()
	if len(s.stale) == 0 {
		return change{}, s.repair()
	}
	return s.commit(lists)
}

func (s *store) tidy(joined []string) change {
	s.mu.Lock()
	defer s.mu.Unlock()
	pause := interval
	if s.damaged {
		pause = s.wait
	}
	if !s.damaged && len(s.stale)+len(s.owed) == 0 && !s.behind || time.Since(s.tried) < pause {
		return change{}
	}
	s.tried = time.Now()
	if s.damaged {
		s.wait = min(max(2*s.wait, time.Second), slowest)
		if s.damaged = !s.read(joined, true); s.damaged {
			return change{}
		}
	}
	out := change{judge: slices.Collect(maps.Keys(s.lists))}
	if len(s.stale)+len(s.owed) == 0 {
		_ = s.repair()
	} else {
		done, _ := s.commit(s.lists)
		out.dropped, out.ended = done.dropped, done.ended
	}
	return out
}

func (s *store) refuse(org string, refused bool) (change, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	l, known := s.lists[org]
	if !refused {
		delete(s.owed, org)
	} else if s.damaged || known && !l.refused {
		s.owed[org] = true
	}
	if !known || l.refused == refused {
		return change{}, nil
	}
	lists := maps.Clone(s.lists)
	l.refused = refused
	lists[org] = l
	return s.commit(lists)
}

func (s *store) release(org string) (change, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.turns++
	if s.damaged {
		return change{}, errStore
	}
	l, known := s.lists[org]
	if !known && !s.stale[org] && !s.behind {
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
	for _, l := range s.lists {
		if l.lost {
			return true
		}
	}
	return s.damaged
}

func validID(s string, limit int) bool {
	return s != "" && len(s) <= limit && !strings.ContainsRune(s, '\ufffd')
}
