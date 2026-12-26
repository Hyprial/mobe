// Which signing key the list believes.
//
// signer is the key of the pinned managing device, or empty while none is known. Only
// rows signed with it are accepted. older are earlier keys; they only verify rows that
// the list already keeps, and update drops one as soon as no row needs it. changes is
// the chain of declarations that ends at signer, kept to pass it on.
//
// follow moves along a chain from anybody, because each declaration is signed by the key
// before it. It ignores a chain that does not start from signer and one that leads back
// to a key of the own chain. confirm is for the word of the managing device itself: the
// same key completes the chain, and another key is only noted in offered.
//
// adopt takes a first key without a declaration, so its callers check that it is the
// word of the managing device. It replaces the rows in the same edit, and update then
// compares: a device with the same join and keys as before keeps its proved connection.
//
// release is for a change of the managing device; see store.go.
//
// An organization with several managing devices has no single signer yet. Such a device
// submits no key and a member adopts none; Org.Sole says so. It also names none to a
// peer: the key that it still uses may be that of a managing device that the peer has
// already given up.
package rosterexchange

import (
	"slices"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/signedroster"
)

func (l *list) follow(chain []Row, org string) error {
	links, err := signedroster.VerifyChanges(signed(chain), org)
	if err != nil {
		return errRequest
	}
	from := slices.IndexFunc(links, func(c signedroster.Change) bool { return c.Previous == l.signer })
	if from < 0 {
		return nil
	}
	own, _ := signedroster.VerifyChanges(signed(l.changes), org)
	for _, c := range links[from:] {
		if slices.ContainsFunc(own, func(o signedroster.Change) bool { return o.Previous == c.Signer }) {
			return nil
		}
	}
	all := slices.Concat(l.changes, chain[from:])
	l.changes = all[max(0, len(all)-signedroster.MaxChanges):]
	l.older = append(slices.Clone(l.older), l.signer)
	l.signer = links[len(links)-1].Signer
	return nil
}

func (l *list) confirm(signer string, chain []Row, org string) {
	if signer != l.signer {
		l.offered = signer
		return
	}
	l.offered = ""
	links, err := signedroster.VerifyChanges(signed(chain), org)
	if err == nil && len(links) > len(l.changes) && links[len(links)-1].Signer == signer {
		l.changes = chain
	}
}

func (l *list) adopt(signer string, chain, rows []Row, org string) []error {
	kept := l.save().Rows
	l.signer, l.older, l.changes, l.rows = signer, nil, nil, signedroster.NewList(org)
	l.confirm(signer, chain, org)
	l.merge(kept)
	return l.merge(rows)
}

func (l *list) release() {
	if l.signer != "" {
		l.older = append(slices.Clone(l.older), l.signer)
	}
	l.signer, l.source, l.changes, l.offered = "", "", nil, ""
}

func (l *list) prune() {
	needed := map[string]bool{}
	for _, row := range l.rows.Rows() {
		f, _ := signedroster.Decode(row.Raw)
		needed[f.Signer] = true
	}
	l.older = slices.DeleteFunc(slices.Clone(l.older), func(k string) bool { return k == l.signer || !needed[k] })
	if l.offered == l.signer {
		l.offered = ""
	}
}

func (x *Exchange) submit(p PutParams, org Org, turn uint64) ([]error, error) {
	if p.Signer == "" {
		if len(p.Rows)+len(p.Changes) > 0 {
			return nil, errRequest
		}
		return nil, x.put(org.ID, turn, func(*list) error { return nil })
	}
	links, err := signedroster.VerifyChanges(signed(p.Changes), org.ID)
	if err != nil || !signedroster.ValidSigner(p.Signer) {
		return nil, errRequest
	}
	if !org.Sole || !org.Manager.is(org.Self) {
		return nil, errAuthority
	}
	if len(links) > 0 && links[len(links)-1].Signer != p.Signer {
		return nil, errSigner
	}
	var refused []error
	err = x.put(org.ID, turn, func(l *list) error {
		if l.signer == "" {
			l.source = org.Self.Device
			refused = l.adopt(p.Signer, p.Changes, p.Rows, org.ID)
			return nil
		}
		if err := l.follow(p.Changes, org.ID); err != nil {
			return err
		}
		if l.signer != p.Signer {
			return errSigner
		}
		l.source = org.Self.Device
		l.confirm(p.Signer, p.Changes, org.ID)
		refused = l.merge(p.Rows)
		return nil
	})
	return refused, err
}

func (x *Exchange) put(org string, turn uint64, edit func(*list) error) error {
	return x.apply(org, nil, func(l *list) error {
		if x.store.turns != turn {
			return errOrg
		}
		return edit(l)
	})
}

func (o Org) word(l list) *string {
	if !o.Sole || !o.Manager.is(o.Self) {
		return nil
	}
	return optional(l.signer)
}

func optional(s string) *string {
	if s == "" {
		return nil
	}
	return &s
}
