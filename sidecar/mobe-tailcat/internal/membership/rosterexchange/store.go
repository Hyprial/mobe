// Package rosterexchange keeps the signed device list of each organization beside the
// membership store, passes it between devices, and remembers which connection keys
// were proved. Contract: contract/org-network/signed-roster.md and
// contract/sidecar-tailcat/signed-roster-v1.md.
//
// An organization is in the store only after the local daemon handed over a trusted
// signing key for it. Without one this package dials nobody for it and recognizes no key.
//
// Unlike the signing key file, a damaged file is an error and never an empty list: an
// empty list would forget removals. The file is then left as it is and every use fails.
// All rows in the file have to pass the same check as received rows.
//
// Every change goes through update. It deletes each proved key whose row is no longer
// active or has another join or other long-term keys, and reports the deleted keys so
// that the caller can close their connections. A list value is never changed in place.
// After a failed write the content on disk is unknown, so the next update writes even
// when nothing changed.
package rosterexchange

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"maps"
	"os"
	"slices"
	"strings"
	"sync"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/privatefs"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/redeemproof"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/signedroster"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/strictjson"
)

const (
	schemaVersion = 1
	maxTrusted    = 64
)

type Error string

func (e Error) Error() string { return string(e) }

const (
	errRequest = Error("BAD_REQUEST")
	errOrg     = Error("MEMBERSHIP_NOT_INITIALIZED")
	errStore   = Error("MEMBERSHIP_STORE_INVALID")
	errRefused = Error("ROSTER_REFUSED")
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
	trusted []string
	rows    signedroster.List
	proven  map[string]proven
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

func (l list) digest() string {
	h := sha256.New()
	for _, row := range l.rows.Rows() {
		for _, part := range [][]byte{row.Raw, row.Signature} {
			h.Write(binary.BigEndian.AppendUint32(nil, uint32(len(part))))
			h.Write(part)
		}
	}
	return hex.EncodeToString(h.Sum(nil))
}

type savedList struct {
	Trusted []string `json:"trusted"`
	Rows    []Row    `json:"rows"`
	Proven  []proven `json:"proven"`
}

type document struct {
	SchemaVersion int                  `json:"schemaVersion"`
	Tailnets      map[string]savedList `json:"tailnets"`
}

type store struct {
	mu        sync.Mutex
	path      string
	damaged   bool
	uncertain bool
	lists     map[string]list
}

func load(path string) *store {
	s := &store{path: path, lists: map[string]list{}}
	if _, err := os.Lstat(path); os.IsNotExist(err) {
		return s
	}
	s.damaged = true
	if privatefs.File(path) != nil {
		return s
	}
	data, err := os.ReadFile(path)
	var doc document
	if err != nil || strictjson.Exact(data, &doc) != nil || doc.SchemaVersion != schemaVersion {
		return s
	}
	lists := map[string]list{}
	for org, saved := range doc.Tailnets {
		l, ok := saved.open(org)
		if !ok {
			return s
		}
		lists[org] = l
	}
	s.lists, s.damaged = lists, false
	return s
}

func (saved savedList) open(org string) (list, bool) {
	if !validTrusted(saved.Trusted) || len(saved.Trusted) == 0 {
		return list{}, false
	}
	rows, refused := signedroster.NewList(org).Merge(signed(saved.Rows), saved.Trusted)
	if slices.ContainsFunc(refused, func(err error) bool { return err != nil }) || len(rows.Rows()) != len(saved.Rows) {
		return list{}, false
	}
	l := list{trusted: saved.Trusted, rows: rows, proven: map[string]proven{}}
	used := map[string]bool{}
	for _, p := range saved.Proven {
		if _, err := redeemproof.ParsePublic(p.ConnectionPublic); err != nil || used[p.ConnectionPublic] || !l.fits(p) {
			return list{}, false
		}
		used[p.ConnectionPublic], l.proven[p.Device] = true, p
	}
	return l, len(l.proven) == len(saved.Proven)
}

func validTrusted(keys []string) bool {
	return len(keys) <= maxTrusted && !slices.ContainsFunc(keys, func(k string) bool { return !signedroster.ValidSigner(k) })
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
}

func (s *store) update(org string, edit func(*list) error) (change, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.damaged {
		return change{}, errStore
	}
	before, known := s.lists[org]
	if !known {
		before.rows = signedroster.NewList(org)
	}
	next := list{trusted: before.trusted, rows: before.rows, proven: maps.Clone(before.proven)}
	if next.proven == nil {
		next.proven = map[string]proven{}
	}
	if err := edit(&next); err != nil {
		return change{}, err
	}
	maps.DeleteFunc(next.proven, func(_ string, p proven) bool { return !next.fits(p) })
	out := change{list: before.digest() != next.digest() || !slices.Equal(before.trusted, next.trusted)}
	for device, p := range before.proven {
		if !next.recognizes(device, p.ConnectionPublic) {
			out.dropped = append(out.dropped, p.ConnectionPublic)
		}
	}
	if known && !s.uncertain && !out.list && maps.Equal(before.proven, next.proven) {
		return out, nil
	}
	lists := maps.Clone(s.lists)
	lists[org] = next
	if err := s.write(lists); err != nil {
		return change{}, err
	}
	return out, nil
}

func (s *store) write(lists map[string]list) error {
	doc := document{schemaVersion, map[string]savedList{}}
	for org, l := range lists {
		saved := savedList{Trusted: l.trusted, Rows: []Row{}, Proven: []proven{}}
		for _, row := range l.rows.Rows() {
			saved.Rows = append(saved.Rows, Row(row))
		}
		for _, device := range slices.Sorted(maps.Keys(l.proven)) {
			saved.Proven = append(saved.Proven, l.proven[device])
		}
		doc.Tailnets[org] = saved
	}
	data, err := json.Marshal(doc)
	if err != nil || privatefs.Write(s.path, data) != nil {
		s.uncertain = true
		return errStore
	}
	s.lists, s.uncertain = lists, false
	return nil
}

func (s *store) forget(org string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if _, ok := s.lists[org]; !ok {
		return
	}
	lists := maps.Clone(s.lists)
	delete(lists, org)
	if s.write(lists) != nil {
		s.lists = lists
	}
}

func (l *list) trust(keys []string) error {
	all := slices.Concat(l.trusted, keys)
	slices.Sort(all)
	all = slices.Compact(all)
	if len(all) == 0 || !validTrusted(all) {
		return errRequest
	}
	l.trusted = all
	return nil
}

func (l *list) merge(rows []Row) []error {
	next, refused := l.rows.Merge(signed(rows), l.trusted)
	l.rows = next
	return refused
}

func validID(s string, limit int) bool {
	return s != "" && len(s) <= limit && !strings.ContainsRune(s, '\ufffd')
}
