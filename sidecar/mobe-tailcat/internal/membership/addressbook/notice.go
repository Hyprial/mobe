// The notice that the address of this device has changed, on a control connection:
//
//	address-notice   the changed device names itself, its new address and its number
//	address-challenge   a random number
//	address-proof    the proof of package connproof for that number
//	address-saved    the receiver has the address on disk
//
// The receiver takes the address only when all of this holds, and otherwise keeps what it
// has: the proof shows that the connection belongs to the device it names, with the keys of
// its active row here; the address names the server key of that row; the number is higher
// than the one it has; and the device answers at the new address. It checks the row again
// just before it writes. A notice that says what it already has is confirmed after the
// proof alone. It always sends a challenge first and refuses in one way, so
// that a stranger does not learn which devices are members. The connection may be older
// than the lease: a member that was away long is exactly the one that needs the address.
//
// The changed device keeps a receiver in its file until address-saved arrives. Step runs
// every second in the maintenance loop and starts what is due, each device again after
// retry. A peer that refuses before the challenge does not know the notice and is asked
// again after refusal. A managing device waits until its own row has the new address,
// because a receiver reads the roster at once. One task per server key checks the ready
// organizations in this step's order and sends through the first that is still open
// and has a local master key. The checks and the send share one time limit.
//
// The names of the operations are literals where they are sent and compared, so that
// scripts/ci/check_orgfs_layering.py sees them. Both sides dial through Host.Dial.
//
// Known limit: two devices that change at the same time and lose their old relay cannot
// find each other; one of them needs a new invitation.
package addressbook

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"net"
	"slices"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/connproof"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/rosterexchange"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/redeemproof"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/strictjson"
)

const (
	challengeEvent = "address-challenge"
	savedEvent     = "address-saved"

	dialLimit  = 10 * time.Second
	limit      = 3 * dialLimit
	retry      = 2 * dialLimit
	refusal    = 10 * time.Minute
	mostAtOnce = 8
	frameLimit = 64 << 10
)

var errRefused = errors.New("address notice refused")
var errUnknown = errors.New("the peer does not know address notices")

type request struct {
	V         int             `json:"v"`
	Op        string          `json:"op"`
	RequestID string          `json:"requestId"`
	Params    json.RawMessage `json:"params"`
}

type reply struct {
	V         int             `json:"v"`
	Event     string          `json:"event"`
	RequestID string          `json:"requestId"`
	Op        string          `json:"op"`
	Data      json.RawMessage `json:"data,omitempty"`
	Code      string          `json:"code,omitempty"`
	Message   string          `json:"message,omitempty"`
}

type notice struct {
	TailnetID string `json:"tailnetId"`
	DeviceID  string `json:"deviceId"`
	Address   string `json:"address"`
	Number    int64  `json:"number"`
}

type challenge struct {
	Nonce []byte `json:"nonce"`
}

type proof struct {
	Answer []byte `json:"answer"`
}

func send(conn net.Conn, frame any) error { return json.NewEncoder(conn).Encode(frame) }

func read(conn net.Conn, frame any) error {
	line, _, err := strictjson.Frame(conn, frameLimit)
	if err != nil {
		return err
	}
	return strictjson.Exact(line, frame)
}

func between(org, connecting, master, server string, accepting rosterexchange.Member, connection string, nonce []byte) connproof.Exchange {
	return connproof.Exchange{
		Nonce: [32]byte(nonce), Org: org,
		ConnectingDevice: connecting, ConnectingMaster: master, ConnectingServer: server,
		AcceptingDevice: accepting.Device, AcceptingMaster: accepting.MasterPublic, AcceptingServer: accepting.ServerPublic,
		ConnectionPublic: connection,
	}
}

func (b *Book) Serve(conn net.Conn, frame []byte, peer string, deadline time.Time) bool {
	var r request
	if b == nil || strictjson.Exact(frame, &r) != nil || r.V != rosterexchange.Version || r.Op != "address-notice" {
		return false
	}
	if r.RequestID == "" || len(r.RequestID) > 128 {
		return true
	}
	out := reply{V: rosterexchange.Version, Event: savedEvent, RequestID: r.RequestID, Op: "address-notice"}
	server, err := b.accept(conn, r, peer, deadline)
	if err != nil {
		out.Event, out.Code = "error", "MEMBER_CONFLICT"
	}
	_ = send(conn, out)
	if err == nil {
		b.host.Moved(server)
	}
	return true
}

func (b *Book) accept(conn net.Conn, r request, peer string, deadline time.Time) (string, error) {
	var n notice
	if err := strictjson.Exact(r.Params, &n); err != nil {
		return "", err
	}
	nonce := make([]byte, 32)
	if _, err := rand.Read(nonce); err != nil {
		return "", err
	}
	data, _ := json.Marshal(challenge{nonce})
	if err := send(conn, reply{V: r.V, Event: challengeEvent, RequestID: r.RequestID, Op: "address-notice", Data: data}); err != nil {
		return "", err
	}
	_ = conn.SetReadDeadline(earlier(deadline, dialLimit))
	var answer request
	var p proof
	if err := read(conn, &answer); err != nil {
		return "", err
	}
	if answer.V != r.V || answer.Op != "address-proof" || answer.RequestID != r.RequestID ||
		strictjson.Exact(answer.Params, &p) != nil || len(p.Answer) != 32 {
		return "", errRefused
	}
	org, member, err := b.member(n)
	if err != nil {
		return "", err
	}
	if !connproof.Verify(org.Server, between(org.ID, member.Device, member.MasterPublic, member.ServerPublic, org.Self, peer, nonce), [32]byte(p.Answer)) ||
		!b.names(n.Address, member.ServerPublic) {
		return "", errRefused
	}
	said := stated{n.Address, n.Number}
	if known, err := b.check(member.ServerPublic, said); known || err != nil {
		return member.ServerPublic, err
	}
	if !b.answers(org, member, n.Address, deadline) {
		return "", errRefused
	}
	if _, now, err := b.member(n); err != nil || now.MasterPublic != member.MasterPublic || now.ServerPublic != member.ServerPublic {
		return "", errRefused
	}
	return member.ServerPublic, b.learn(member.ServerPublic, said)
}

func (b *Book) check(server string, said stated) (bool, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	known := b.saved.Learned[server]
	if said.Number <= 0 || said.Number < known.Number || said.Number == known.Number && said != known {
		return false, errOutdated
	}
	return said == known, nil
}

func (b *Book) member(n notice) (rosterexchange.Org, rosterexchange.Member, error) {
	org, open := b.host.Org(n.TailnetID)
	at := slices.IndexFunc(org.Members, func(m rosterexchange.Member) bool { return m.Device == n.DeviceID })
	if !open || at < 0 {
		return org, rosterexchange.Member{}, errRefused
	}
	return org, org.Members[at], nil
}

func (b *Book) answers(org rosterexchange.Org, member rosterexchange.Member, address string, deadline time.Time) bool {
	ctx, cancel := context.WithDeadline(context.WithValue(context.Background(), exactly{}, true), earlier(deadline, dialLimit))
	defer cancel()
	member.Address = address
	conn, err := b.host.Dial(ctx, org, member)
	if err != nil {
		return false
	}
	conn.Close()
	return true
}

func earlier(deadline time.Time, most time.Duration) time.Time {
	if end := time.Now().Add(most); end.Before(deadline) {
		return end
	}
	return deadline
}

func (b *Book) Step(ctx context.Context, start func(func())) {
	if b == nil {
		return
	}
	b.mu.Lock()
	quiet := b.stored && len(b.saved.Pending) == 0
	b.mu.Unlock()
	if quiet {
		return
	}
	peers := b.host.Peers()
	ready := make(map[string][]Peer)
	for _, p := range peers {
		if p.Ready {
			server := p.Member.ServerPublic
			ready[server] = append(ready[server], p)
		}
	}
	b.mu.Lock()
	if !b.stored && b.begin(peers) != nil {
		b.mu.Unlock()
		return
	}
	now, own := time.Now(), b.saved.Own
	var tasks []func()
	for _, p := range peers {
		server := p.Member.ServerPublic
		if !p.Ready || b.running == mostAtOnce || now.Before(b.due[server]) || !slices.Contains(b.saved.Pending, server) {
			continue
		}
		b.running++
		b.due[server] = now.Add(refusal)
		candidates := ready[server]
		tasks = append(tasks, func() {
			err := b.tellReady(ctx, candidates, own)
			if err == nil {
				err = b.heard(server, own.Number)
			}
			b.mu.Lock()
			defer b.mu.Unlock()
			b.running--
			if !errors.Is(err, errUnknown) {
				b.due[server] = now.Add(retry)
			}
		})
	}
	b.mu.Unlock()
	for _, task := range tasks {
		start(task)
	}
}

func (b *Book) tellReady(ctx context.Context, candidates []Peer, own stated) error {
	ctx, cancel := context.WithTimeout(ctx, limit)
	defer cancel()
	for _, p := range candidates {
		if err := ctx.Err(); err != nil {
			return err
		}
		org, open := b.host.Org(p.Org)
		if open && !org.Master.IsZero() {
			return b.tell(ctx, org, p, own)
		}
	}
	return errRefused
}

func (b *Book) tell(ctx context.Context, org rosterexchange.Org, p Peer, own stated) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	dialing, stop := context.WithTimeout(ctx, dialLimit)
	conn, err := b.host.Dial(dialing, org, p.Member)
	stop()
	if err != nil {
		return err
	}
	defer conn.Close()
	defer context.AfterFunc(ctx, func() { conn.Close() })()
	id := rand.Text()
	data, _ := json.Marshal(notice{org.ID, org.Self.Device, own.Address, own.Number})
	if err := send(conn, request{V: rosterexchange.Version, Op: "address-notice", RequestID: id, Params: data}); err != nil {
		return err
	}
	var asked, saved reply
	var c challenge
	if err := read(conn, &asked); err != nil {
		return err
	}
	if asked.Event == "error" && asked.RequestID == id {
		return errUnknown
	}
	if asked.Event != challengeEvent || asked.RequestID != id || strictjson.Exact(asked.Data, &c) != nil || len(c.Nonce) != 32 {
		return errRefused
	}
	server, err := redeemproof.ParsePublic(p.Member.ServerPublic)
	if err != nil {
		return err
	}
	connection, err := keys.DeriveClientPrivate(org.Master, server)
	if err != nil {
		return err
	}
	answer, err := connproof.Prove(org.Master, between(org.ID, org.Self.Device, org.Self.MasterPublic, org.Self.ServerPublic, p.Member, connection.Public().String(), c.Nonce))
	if err != nil {
		return err
	}
	data, _ = json.Marshal(proof{answer[:]})
	if err := send(conn, request{V: rosterexchange.Version, Op: "address-proof", RequestID: id, Params: data}); err != nil {
		return err
	}
	if err := read(conn, &saved); err != nil {
		return err
	}
	if saved.Event != savedEvent || saved.RequestID != id {
		return errRefused
	}
	return nil
}
