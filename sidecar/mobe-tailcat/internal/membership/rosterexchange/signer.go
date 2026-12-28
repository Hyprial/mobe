// Which signing keys the list believes.
//
// signer is the key of the first managing device, or empty while none is known, and
// source names that device; see store.go. older are earlier keys; they only verify rows
// that the list already keeps, and update drops one as soon as no row needs it. changes is
// the chain of declarations that ends at signer. confirmed holds the declarations with
// which signer confirms the keys of other managing devices. declared puts both together,
// to store them and to pass them on.
//
// follow moves along a chain from anybody, because each declaration is signed by the key
// before it. It ignores a chain that does not start from signer and one that leads back
// to a key of the own chain. A new signer ends every confirmation of the one before.
// confirm is for the word of a managing device itself: the same key completes the chain,
// and another key is only noted in offered.
//
// A confirmation by itself accepts nothing. keys returns the confirmed keys that count now:
// the device has to be a managing device here, active, of the same known account as the
// first one, and its row has to name that key. Both rows have to be signed by signer, and
// merge takes the row of a managing device from nobody else. So a device that is removed,
// or that only stops managing, signs nothing new from that moment, while the rows that are
// already kept stay readable. When a device changes its key there may be two
// confirmations; the one that its row names wins. trusts tells whether two lists hold the
// same keys; data connections are judged again when they do not, because View asks too.
//
// adopt takes a first key without a declaration, so its callers check that it is the
// word of a managing device. It replaces the rows in the same edit, and update then
// compares: a device with the same join and keys as before keeps its proved connection.
//
// done compares a void active row with the list by its spaces, account and keys. A field
// that is null in the void row was not known to its signer and is not compared. For a
// removal the state is enough.
//
// merge takes rows of every key that counts. take is its second half, for the keys of other
// managing devices: it tries the rows again that no other key fitted. The rows that the
// daemon of such a device submits count only when they have its own key.
//
// yield is for the whole list of the first managing device. Rows whose key no longer
// counts and that the first one does not have are void, whether their signer lost its place
// or changed its key: nobody else takes them, so without this the lists would differ for
// ever. A row that the first one still has stays, also one that it signed before it changed
// its own key. The device that signed void rows as a managing device that lost its place
// notes them in voided until the list says the same or a further state, so that the owner
// can be asked to do them again. redo adds the ones that it still keeps. After a change of
// its key it signs them again by itself, because the daemon compares the list with its table.
//
// A removal is not void. A device that took it while its key counted holds it apart from
// the shared rows; see Hold in signedroster. release holds every removal in the same way
// before the next key brings its rows. Each device hands what it holds to the first
// one with every exchange. That one does not obey it: reported keeps it for the owner to
// decide, as long as the own list still has the device in that join. It counts only when
// signedBy finds the key in the row of another device of the owner's account.
//
// release is for a change of the managing device; see store.go.
//
// With several managing devices a new list needs one that begins. The daemon knows the
// order and says so with first; any other device that has no key yet is refused. A
// managing device pins itself and therefore asks the others for the key.
//
// waits says that a lost list has to arrive from another device before this one may use or
// sign one. A managing device waits too while there are others. The first one then also
// takes back a key that the others say is its own. submit still compares that key with the
// one of the daemon, so nothing is signed when they differ.
package rosterexchange

import (
	"cmp"
	"slices"
	"strings"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/signedroster"
)

type confirmed struct {
	device string
	key    string
	row    Row
}

func declarations(received []Row, org string) (chain, others []signedroster.Change, err error) {
	all, err := signedroster.VerifyChanges(signed(received), org)
	chain, others = signedroster.Split(all)
	return chain, others, err
}

func (l list) declared() []Row {
	over := len(l.changes) + len(l.confirmed) - signedroster.MaxChanges
	out := append([]Row{}, l.changes[max(0, over):]...)
	for _, c := range l.confirmed {
		out = append(out, c.row)
	}
	return out
}

func (l *list) follow(received []Row, org string) error {
	chain, others, err := declarations(received, org)
	if err != nil {
		return errRequest
	}
	l.move(chain, received[:len(chain)], org)
	l.trust(others, received[len(chain):], org)
	return nil
}

func (l *list) move(links []signedroster.Change, chain []Row, org string) {
	from := slices.IndexFunc(links, func(c signedroster.Change) bool { return c.Previous == l.signer })
	if from < 0 {
		return
	}
	own, _ := signedroster.VerifyChanges(signed(l.changes), org)
	for _, c := range links[from:] {
		if slices.ContainsFunc(own, func(o signedroster.Change) bool { return o.Previous == c.Signer }) {
			return
		}
	}
	all := slices.Concat(l.changes, chain[from:])
	l.changes = all[max(0, len(all)-signedroster.MaxChanges):]
	l.retire(func(confirmed) bool { return true })
	l.older = append(l.older, l.signer)
	l.signer = links[len(links)-1].Signer
}

func (l *list) retire(gone func(confirmed) bool) {
	l.older = slices.Clone(l.older)
	kept := []confirmed{}
	for _, c := range l.confirmed {
		if gone(c) {
			l.older = append(l.older, c.key)
		} else {
			kept = append(kept, c)
		}
	}
	l.confirmed = kept
}

func (l *list) report(rows []Row) {
	for _, row := range rows {
		_, err := l.rows.Hold(signed([]Row{row}))
		if err == nil && l.source == l.self && !slices.ContainsFunc(l.reported, row.equal) {
			l.reported = append(slices.Clone(l.reported), row)
		}
	}
}

func (l list) signedBy(signer string) string {
	first, _ := l.rows.Row(l.source)
	account := optionalText(first.Fields().UID)
	for _, row := range l.rows.Rows() {
		f, _ := signedroster.Decode(row.Raw)
		if account != "" && optionalText(f.UID) == account && optionalText(f.SigningPublic) == signer {
			return f.Device
		}
	}
	return ""
}

func (l list) settled(reported Row) bool {
	f, _ := signedroster.Decode(reported.Raw)
	row, _ := l.rows.Row(f.Device)
	mine := row.Fields()
	return f.State == signedroster.StateActive || mine.State != signedroster.StateActive || mine.Join > f.Join || l.signedBy(f.Signer) == ""
}

func (l *list) trust(others []signedroster.Change, rows []Row, org string) {
	for i, c := range others {
		row, _ := l.rows.Row(c.Device)
		named := optionalText(row.Fields().SigningPublic)
		if c.Previous != l.signer || c.Device == l.source || slices.ContainsFunc(l.confirmed, func(o confirmed) bool {
			return o.device == c.Device && (o.key == c.Signer || o.key == named)
		}) {
			continue
		}
		next := *l
		next.retire(func(o confirmed) bool { return o.device == c.Device })
		next.confirmed = append(next.confirmed, confirmed{c.Device, c.Signer, rows[i]})
		slices.SortFunc(next.confirmed, func(a, b confirmed) int { return strings.Compare(a.device, b.device) })
		if len(next.confirmed) <= signedroster.MaxChanges && next.consistent(org) {
			*l = next
		}
	}
}

func (l list) consistent(org string) bool {
	_, _, err := declarations(l.declared(), org)
	return err == nil
}

func (l list) keys() []string {
	first, _ := l.rows.Row(l.source)
	owner := first.Fields()
	account := optionalText(owner.UID)
	out := []string{}
	for _, c := range l.confirmed {
		row, _ := l.rows.Row(c.device)
		f := row.Fields()
		if slices.Contains(l.managers, c.device) && f.State == signedroster.StateActive && owner.State == signedroster.StateActive &&
			f.Signer == l.signer && owner.Signer == l.signer && account != "" && optionalText(f.UID) == account && optionalText(f.SigningPublic) == c.key {
			out = append(out, c.key)
		}
	}
	return out
}

func (l list) trusts(as list) bool {
	return l.signer == as.signer && slices.EqualFunc(l.confirmed, as.confirmed, func(a, b confirmed) bool { return a.row.equal(b.row) })
}

func (l list) reserved(device string) bool {
	return device == l.source || slices.Contains(l.managers, device) ||
		slices.ContainsFunc(l.confirmed, func(c confirmed) bool { return c.device == device })
}

func (l *list) merge(rows []Row) []error {
	next, refused := l.rows.Merge(signed(rows), []string{l.signer})
	l.rows = next
	return l.take(rows, refused, l.keys())
}

func (l *list) take(rows []Row, refused []error, keys []string) []error {
	if len(keys) == 0 {
		return refused
	}
	again, at := []Row{}, []int{}
	for i, row := range rows {
		if f, err := signedroster.Decode(row.Raw); err == nil && refused[i] == signedroster.ErrSigner && !l.reserved(f.Device) {
			again, at = append(again, row), append(at, i)
		}
	}
	next, errs := l.rows.Merge(signed(again), keys)
	l.rows = next
	for i, err := range errs {
		refused[at[i]] = err
	}
	return refused
}

func (l *list) yield(theirs []Row) {
	before, counts := *l, append(l.keys(), l.signer)
	shared := map[string]bool{}
	for _, row := range theirs {
		shared[digestOf([]Row{row})] = true
	}
	void, rows := []string{}, []signedroster.Signed{}
	for _, row := range l.rows.Rows() {
		if f, _ := signedroster.Decode(row.Raw); !slices.Contains(counts, f.Signer) && !shared[digestOf([]Row{Row(row)})] {
			void, rows = append(void, f.Device), append(rows, row)
		}
	}
	if len(void) == 0 {
		return
	}
	l.rows, _ = l.rows.Without(void).Hold(rows)
	l.merge(theirs)
	l.forfeit(before)
}

func (l list) signedHere() []Row {
	row, _ := l.rows.Row(l.self)
	own := optionalText(row.Fields().SigningPublic)
	out := []Row{}
	for _, kept := range l.rows.Rows() {
		if f, _ := signedroster.Decode(kept.Raw); own != "" && f.Signer == own {
			out = append(out, Row(kept))
		}
	}
	return out
}

func (l *list) forfeit(before list) {
	if l.source != l.self {
		l.voided = slices.Concat(l.voided, before.signedHere())
	}
}

func (l list) redo() []Row {
	row, _ := l.rows.Row(l.self)
	own := optionalText(row.Fields().SigningPublic)
	if l.source == "" || l.source == l.self || own == l.signer || slices.Contains(l.keys(), own) {
		return l.voided
	}
	return slices.Concat(l.voided, l.signedHere())
}

func (l list) done(voided Row) bool {
	want, _ := signedroster.Decode(voided.Raw)
	row, _ := l.rows.Row(want.Device)
	got := row.Fields()
	states := []string{"", signedroster.StateActive, signedroster.StateDeviceRemoved, signedroster.StateMemberRemoved}
	further := cmp.Or(cmp.Compare(got.Join, want.Join), cmp.Compare(slices.Index(states, got.State), slices.Index(states, want.State)))
	same := func(mine, wanted *string) bool { return wanted == nil || optionalText(mine) == *wanted }
	return further > 0 || further == 0 && (want.State != signedroster.StateActive || slices.Equal(got.Spaces, want.Spaces) &&
		same(got.UID, want.UID) && same(got.DeviceUID, want.DeviceUID) && same(got.SigningPublic, want.SigningPublic) &&
		same(got.MasterPublic, want.MasterPublic) && same(got.ServerPublic, want.ServerPublic))
}

func (l *list) confirm(signer string, received []Row, org string) {
	if signer != l.signer {
		l.offered = signer
		return
	}
	l.offered = ""
	chain, others, err := declarations(received, org)
	if err != nil {
		return
	}
	if len(chain) > len(l.changes) && chain[len(chain)-1].Signer == signer {
		next := *l
		if next.changes = received[:len(chain)]; next.consistent(org) {
			*l = next
		}
	}
	l.trust(others, received[len(chain):], org)
}

func (l *list) adopt(signer string, declared, rows []Row, org string) []error {
	before, kept := *l, l.save().Rows
	l.signer, l.older, l.changes, l.confirmed = signer, nil, nil, nil
	l.rows, _ = signedroster.NewList(org).Hold(l.rows.Held())
	l.confirm(signer, declared, org)
	refused := l.merge(slices.Concat(kept, rows))
	l.forfeit(before)
	return refused[len(kept):]
}

func (l *list) release() {
	l.rows, _ = l.rows.Hold(l.rows.Rows())
	l.retire(func(confirmed) bool { return true })
	if l.signer != "" {
		l.older = append(l.older, l.signer)
	}
	l.signer, l.source, l.changes, l.offered, l.reported = "", "", nil, "", nil
}

func (l *list) prune() {
	l.retire(func(c confirmed) bool {
		row, known := l.rows.Row(c.device)
		return known && row.Fields().State != signedroster.StateActive
	})
	l.voided = slices.DeleteFunc(slices.Clone(l.voided), l.done)
	l.reported = slices.DeleteFunc(slices.Clone(l.reported), l.settled)
	needed := map[string]bool{}
	for _, row := range l.rows.Rows() {
		f, _ := signedroster.Decode(row.Raw)
		needed[f.Signer] = true
	}
	for _, c := range l.confirmed {
		delete(needed, c.key)
	}
	l.older = slices.DeleteFunc(l.older, func(k string) bool { return k == l.signer || !needed[k] })
	slices.Sort(l.older)
	l.older = slices.Compact(l.older)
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
	links, others, err := declarations(p.Changes, org.ID)
	if err != nil || !signedroster.ValidSigner(p.Signer) {
		return nil, errRequest
	}
	if !org.Manager.is(org.Self) {
		return nil, errAuthority
	}
	if len(links) > 0 && links[len(links)-1].Signer != p.Signer || len(others) > 0 && others[0].Previous != p.Signer {
		return nil, errSigner
	}
	several := len(org.Managers) > 1
	var refused []error
	err = x.put(org.ID, turn, org.edit(func(l *list) error {
		if l.signer == "" {
			if org.waits(*l) {
				return errStore
			}
			if several && !p.First {
				return errAuthority
			}
			l.source = org.Self.Device
			refused = l.adopt(p.Signer, p.Changes, p.Rows, org.ID)
			return nil
		}
		if l.source == "" && (!several || l.signer == p.Signer) {
			l.source = org.Self.Device
		}
		if l.source != org.Self.Device {
			if len(p.Changes) > 0 {
				return errRequest
			}
			if !slices.Contains(l.keys(), p.Signer) {
				return errAuthority
			}
			_, refused = l.rows.Merge(signed(p.Rows), nil)
			refused = l.take(p.Rows, refused, []string{p.Signer})
			return nil
		}
		if err := l.follow(p.Changes, org.ID); err != nil {
			return err
		}
		if l.signer != p.Signer {
			return errSigner
		}
		l.retire(func(c confirmed) bool { return !org.manages(c.device) })
		l.confirm(p.Signer, p.Changes, org.ID)
		refused = l.merge(p.Rows)
		return nil
	}))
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

func Devices[T any](all []T, id func(T) string) []string {
	out := []string{}
	for _, one := range all {
		out = append(out, id(one))
	}
	return out
}

func (o Org) manages(device string) bool { return slices.Contains(o.Managers, device) }

func (o Org) waits(l list) bool {
	return l.lost && (!o.Manager.is(o.Self) || len(o.Managers) > 1)
}

func (o Org) speaks(peer Member) bool {
	return o.Manager.is(peer) || o.Manager.is(o.Self) && o.manages(peer.Device)
}

func (o Org) edit(edit func(*list) error) func(*list) error {
	return func(l *list) error {
		l.self, l.managers = o.Self.Device, o.Managers
		return edit(l)
	}
}

func (o Org) word(l list) (*string, string) {
	if !o.Manager.is(o.Self) || !o.manages(cmp.Or(l.source, o.Self.Device)) || l.source == "" && len(o.Managers) > 1 {
		return nil, ""
	}
	if len(o.Managers) == 1 {
		return optional(l.signer), ""
	}
	return optional(l.signer), l.source
}

func optional(s string) *string {
	if s == "" {
		return nil
	}
	return &s
}

func optionalText(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}
