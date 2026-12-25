// Which of two rows of one device wins: the higher join, then member-removed over
// device-removed over active, then the higher n, then the higher SHA-256 of the raw
// bytes, then the higher signature. The last step only matters when one signer signed
// the same bytes twice. The order is total, so the result does not depend on arrival
// order, grouping or repeats. Both removed states stop communication.
//
// The methods of List never change it. Merge returns the list with the received rows
// added; its errors match received by index, are nil for a valid row also when another
// row wins, and a refused row does not affect the others. Rows returns the winning rows
// in device order, ready to store or pass on.
//
// NextChange returns the numbers for the next active row within the current join and
// refuses a removed device. NextRemoval is for a row that is or becomes removed, with
// the state it will have: a removal, a removed device whose person is removed too, or a
// removed row that is signed again. It refuses a state that is not a removed state, and
// one that would lose to the winning row. NextJoin is for a row that admits a device by a new invitation. All take one
// above the n of the winning row: n only decides between rows of the same join and
// state, so a higher n in a row that lost does not matter.
//
// MayCommunicate decides from the local list alone: both devices must be active with
// both node keys, as their connections show them, equal to their rows. When the two
// devices have different problems, removed is reported before unknown, and unknown
// before a key mismatch.
//
// Pair names the current rows of two such devices with one account each in one space.
// Both devices compute it on their own and seal direct messages with it. It covers what
// a message relies on and leaves out n and every other device, so an unrelated change
// does not stop a message. The daemon computes the same; the shared cases are in pair.json.

package signedroster

import (
	"bytes"
	"cmp"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"maps"
	"slices"
	"strconv"
)

var (
	ErrRemoved   = errors.New("device is removed")
	ErrExhausted = errors.New("row number cannot rise further")
)

func compareRows(a, b Row) int {
	x, y := sha256.Sum256(a.signed.Raw), sha256.Sum256(b.signed.Raw)
	return cmp.Or(
		cmp.Compare(a.fields.Join, b.fields.Join),
		cmp.Compare(stateRank[a.fields.State], stateRank[b.fields.State]),
		cmp.Compare(a.fields.N, b.fields.N),
		bytes.Compare(x[:], y[:]),
		bytes.Compare(a.signed.Signature, b.signed.Signature),
	)
}

type List struct {
	org  string
	rows map[string]Row
}

func NewList(org string) List { return List{org: org} }

func (l List) Merge(received []Signed, trusted []string) (List, []error) {
	next := List{org: l.org, rows: map[string]Row{}}
	maps.Copy(next.rows, l.rows)
	refused := make([]error, len(received))
	for i, record := range received {
		row, err := Verify(record, trusted, l.org)
		if err != nil {
			refused[i] = err
			continue
		}
		device := row.fields.Device
		if current, ok := next.rows[device]; !ok || compareRows(row, current) > 0 {
			next.rows[device] = row
		}
	}
	return next, refused
}

func (l List) Row(device string) (Row, bool) {
	row, ok := l.rows[device]
	return row, ok
}

func (l List) Rows() []Signed {
	out := make([]Signed, 0, len(l.rows))
	for _, device := range slices.Sorted(maps.Keys(l.rows)) {
		out = append(out, l.rows[device].Signed())
	}
	return out
}

func (l List) NextChange(device string) (join, n uint64, err error) {
	return l.within(device, StateActive)
}

func (l List) NextRemoval(device, state string) (join, n uint64, err error) {
	if stateRank[state] == 0 {
		return 0, 0, ErrInvalid
	}
	return l.within(device, state)
}

func (l List) within(device, state string) (uint64, uint64, error) {
	current := l.rows[device].fields
	if stateRank[state] < stateRank[current.State] {
		return 0, 0, ErrRemoved
	}
	return l.next(device, max(1, current.Join))
}

func (l List) NextJoin(device string) (join, n uint64, err error) {
	return l.next(device, l.rows[device].fields.Join+1)
}

func (l List) next(device string, join uint64) (uint64, uint64, error) {
	n := l.rows[device].fields.N + 1
	if join > MaxNumber || n > MaxNumber {
		return 0, 0, ErrExhausted
	}
	return join, n, nil
}

type Peer struct {
	Device       string
	MasterPublic string
	ServerPublic string
}

type Decision int

const (
	DeviceUnknown Decision = iota
	DeviceRemoved
	KeyMismatch
	Allowed
)

func (l List) MayCommunicate(a, b Peer) Decision {
	x, y := l.admits(a), l.admits(b)
	for _, decision := range []Decision{DeviceRemoved, DeviceUnknown, KeyMismatch} {
		if x == decision || y == decision {
			return decision
		}
	}
	return Allowed
}

func (l List) admits(p Peer) Decision {
	row, ok := l.rows[p.Device]
	switch {
	case !ok:
		return DeviceUnknown
	case row.fields.State != StateActive:
		return DeviceRemoved
	case *row.fields.MasterPublic != p.MasterPublic || *row.fields.ServerPublic != p.ServerPublic:
		return KeyMismatch
	}
	return Allowed
}

const pairPurpose = "mobe-dm-pair-v1\x00"

func (l List) Pair(space string, a, b Peer) (revision string, number uint64, ok bool) {
	if a.Device == b.Device || l.MayCommunicate(a, b) != Allowed {
		return "", 0, false
	}
	if a.Device > b.Device {
		a, b = b, a
	}
	fields := []string{l.org, space}
	for _, p := range []Peer{a, b} {
		f := l.rows[p.Device].fields
		if f.UID == nil || !slices.Contains(f.Spaces, space) {
			return "", 0, false
		}
		fields = append(fields, f.Device, *f.UID, p.MasterPublic, p.ServerPublic, strconv.FormatUint(f.Join, 10))
	}
	message := []byte(pairPurpose)
	for _, field := range fields {
		message = binary.BigEndian.AppendUint32(message, uint32(len(field)))
		message = append(message, field...)
	}
	sum := sha256.Sum256(message)
	return hex.EncodeToString(sum[:]), max(1, binary.BigEndian.Uint64(sum[:8])>>11), true
}
