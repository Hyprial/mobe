// Real membership stores exchange signed lists over in-memory control connections.
// The engine tests in this folder repeat the main path over Tailcat.
//
// reports is off by default: key reports are dropped on the way, so a device that is
// admitted was recognized by its proof. An old device answers like the version before
// this exchange. A device in taps is replaced by a function of the test. talk speaks to
// a real store as a hostile or broken peer would; peer is the key that the transport
// would have authenticated. The first device is the managing device. put is what the
// daemon of a device does; give puts rows into the list of a member, by writing its file
// before it has a signing key and over a control connection later. answerNaming computes
// an answer for a connection key that the test chooses. told holds what the engine would
// be told, dropped the connection keys that it would be asked to close. lists are the two
// files that hold the list of a device, and write puts the same content into both.
// recordAll reports the
// keys of all members, so that every member list has them; proofs are the connection keys
// that a device holds as proved. limit starts to count the exchanges that are dialed from
// one device to another and refuses more than that many, so that devices that call each
// other without a pause fail a test instead of never ending it; rests checks the count.
// newMesh owns one shared TempDir root and registers close via Cleanup (with closeOnce) so
// new dials/accepts are refused, active pipes are closed, every opened device is stopped, and
// all carry/tap/ServeControl goroutines exit under wg before TempDir removes files.
package rostertest

import (
	"bufio"
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/connproof"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/rosterexchange"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/redeemproof"
	"github.com/tailscale/tailcat"
	"tailscale.com/types/key"
)

const org = "root"

type row = rosterexchange.Row

type signer struct{ private ed25519.PrivateKey }

func newSigner(seed string) signer {
	sum := sha256.Sum256([]byte(seed))
	return signer{ed25519.NewKeyFromSeed(sum[:])}
}

func (s signer) public() string {
	return base64.StdEncoding.EncodeToString(s.private.Public().(ed25519.PublicKey))
}

func (s signer) sign(d *device, state string, join, n int, change ...func(map[string]any)) row {
	fields := map[string]any{
		"v": 1, "org": org, "device": d.id, "uid": nil, "deviceUid": nil, "signingPublic": nil,
		"masterPublic": d.masterPublic(), "serverPublic": d.serverPublic(), "spaces": []string{},
		"state": state, "join": join, "n": n, "signer": s.public(),
	}
	for _, edit := range change {
		edit(fields)
	}
	raw, _ := json.Marshal(fields)
	return row{Raw: raw, Signature: ed25519.Sign(s.private, slices.Concat([]byte("mobe-org-roster-row-v1\x00"), raw))}
}

var owner = newSigner("owner")

func active(d *device) row { return owner.sign(d, "active", 1, 1) }

type device struct {
	id             string
	master, server key.NodePrivate
	address        string
	path           string
	m              *membership.Manager
	stop           func()
	mu             sync.Mutex
	dropped        []string
	told           []string
}

func newDevice(id string) *device {
	d := &device{id: id, master: key.NewNode(), server: key.NewNode()}
	info := tailcat.ConnInfo{ServerPublic: tailcat.NodePublic{NodePublic: d.server.Public()}, RegionID: 1}
	d.address = string(info.Addr())
	return d
}

func (d *device) masterPublic() string { return d.master.Public().String() }
func (d *device) serverPublic() string { return d.server.Public().String() }

func (d *device) keyTo(server string) string {
	var public key.NodePublic
	if public.UnmarshalText([]byte(server)) != nil {
		return ""
	}
	derived, err := keys.DeriveClientPrivate(d.master, public)
	if err != nil {
		return ""
	}
	return derived.Public().String()
}

func (d *device) sender() membership.Sender {
	return membership.Sender{Owner: "owner-" + d.id, DeviceID: d.id, MasterPublic: d.masterPublic(), ServerPublic: d.serverPublic(), Address: d.address}
}

func (d *device) member() membership.Member {
	s := d.sender()
	return membership.Member{Owner: s.Owner, DeviceID: s.DeviceID, MasterPublic: s.MasterPublic, ServerPublic: s.ServerPublic,
		ClientPublicByServer: map[string]string{}, Address: s.Address, State: "active", Revision: 1}
}

func (d *device) admits(from *device) bool { return d.m.Admits(from.keyTo(d.serverPublic())) }

type dial struct {
	from, to, op string
	at           time.Duration
}

type mesh struct {
	t       *testing.T
	root    string
	began   time.Time
	devices map[string]*device
	order   []string
	off     bool

	mu        sync.Mutex
	closing   bool
	opened    []*device
	conns     map[net.Conn]struct{}
	wg        sync.WaitGroup
	closeOnce sync.Once
	down      map[[2]string]bool
	hang      map[string]bool
	old       map[string]bool
	taps      map[string]func(net.Conn, *device)
	reports   bool
	dials     []dial
	most      int
}

func (n *mesh) limit(most int) { n.set(func() { n.most, n.dials = most, nil }) }

func (n *mesh) rests(a, b *device) {
	n.t.Helper()
	for _, way := range [][2]string{{a.id, b.id}, {b.id, a.id}} {
		if got := len(n.seen(way[0], way[1], "roster-exchange")); got == 0 || got >= n.most {
			n.t.Errorf("%s asked %s %d times, want 1 to %d", way[0], way[1], got, n.most-1)
		}
	}
}

func (n *mesh) spent(from, to string) bool {
	asked := 0
	for _, d := range n.dials {
		if d.from == from && d.to == to && d.op == "roster-exchange" {
			asked++
		}
	}
	return n.most > 0 && asked >= n.most
}

func newMesh(t *testing.T) *mesh {
	n := &mesh{t: t, root: t.TempDir(), began: time.Now(), devices: map[string]*device{},
		conns: map[net.Conn]struct{}{}, down: map[[2]string]bool{},
		hang: map[string]bool{}, old: map[string]bool{}, taps: map[string]func(net.Conn, *device){}}
	t.Cleanup(n.close)
	return n
}

func (n *mesh) track(c net.Conn) bool {
	n.mu.Lock()
	if n.closing {
		n.mu.Unlock()
		c.Close()
		return false
	}
	n.conns[c] = struct{}{}
	n.mu.Unlock()
	return true
}

func (n *mesh) spawn(fn func(), conns ...net.Conn) bool {
	n.mu.Lock()
	if n.closing {
		n.mu.Unlock()
		for _, c := range conns {
			c.Close()
		}
		return false
	}
	for _, c := range conns {
		n.conns[c] = struct{}{}
	}
	n.wg.Add(1)
	n.mu.Unlock()
	go func() {
		defer n.wg.Done()
		defer func() {
			n.mu.Lock()
			for _, c := range conns {
				delete(n.conns, c)
			}
			n.mu.Unlock()
			for _, c := range conns {
				c.Close()
			}
		}()
		fn()
	}()
	return true
}

func (n *mesh) close() {
	n.closeOnce.Do(func() {
		n.mu.Lock()
		n.closing = true
		conns := make([]net.Conn, 0, len(n.conns))
		for c := range n.conns {
			conns = append(conns, c)
		}
		opened := slices.Clone(n.opened)
		n.mu.Unlock()
		for _, c := range conns {
			c.Close()
		}
		for _, d := range opened {
			d.mu.Lock()
			stop := d.stop
			d.mu.Unlock()
			if stop != nil {
				stop()
			}
		}
		n.wg.Wait()
	})
}

func (n *mesh) set(edit func()) {
	n.mu.Lock()
	defer n.mu.Unlock()
	edit()
}

func (n *mesh) dial(from *device) membership.Dial {
	return func(ctx context.Context, pin membership.Authority) (net.Conn, error) {
		n.mu.Lock()
		closing := n.closing
		to, tap := n.devices[pin.DeviceID], n.taps[pin.DeviceID]
		refused := n.down[[2]string{from.id, pin.DeviceID}] || n.down[[2]string{pin.DeviceID, from.id}] || n.spent(from.id, pin.DeviceID)
		hang := n.hang[pin.DeviceID]
		n.mu.Unlock()
		if closing {
			return nil, errors.New("closing")
		}
		if tap != nil {
			near, far := net.Pipe()
			if !n.track(near) {
				far.Close()
				return nil, errors.New("closing")
			}
			if !n.spawn(func() { tap(far, from) }, far) {
				near.Close()
				return nil, errors.New("closing")
			}
			return near, nil
		}
		if refused || hang || to == nil {
			n.note(from.id, pin.DeviceID, "unreached")
			if hang {
				<-ctx.Done()
			}
			return nil, errors.New("no route")
		}
		near, far := net.Pipe()
		if !n.track(near) {
			far.Close()
			return nil, errors.New("closing")
		}
		if !n.spawn(func() { n.carry(from, to, far) }, far) {
			near.Close()
			return nil, errors.New("closing")
		}
		return near, nil
	}
}

func (n *mesh) note(from, to, op string) {
	n.set(func() { n.dials = append(n.dials, dial{from, to, op, time.Since(n.began)}) })
}

func (n *mesh) seen(from, to, op string) []time.Duration {
	n.mu.Lock()
	defer n.mu.Unlock()
	out := []time.Duration{}
	for _, d := range n.dials {
		if d.from == from && d.to == to && d.op == op {
			out = append(out, d.at)
		}
	}
	return out
}

func (n *mesh) carry(from, to *device, conn net.Conn) {
	defer conn.Close()
	reader := bufio.NewReader(conn)
	frame, err := reader.ReadBytes('\n')
	if err != nil {
		return
	}
	var r membership.Request
	_ = json.Unmarshal(frame, &r)
	n.note(from.id, to.id, r.Op)
	n.mu.Lock()
	closing, old, reports, m := n.closing, n.old[to.id], n.reports, to.m
	n.mu.Unlock()
	if closing || m == nil {
		return
	}
	if r.Op == "member-announce" && !reports {
		return
	}
	if old && r.V != membership.PeerVersion {
		_, err := membership.Parse(frame, true)
		_ = json.NewEncoder(conn).Encode(membership.Response{V: membership.PeerVersion, Event: "error", RequestID: r.RequestID, Op: r.Op,
			Code: membership.Code(err), Message: "Membership operation failed."})
		return
	}
	near, far := net.Pipe()
	defer near.Close()
	if !n.spawn(func() { m.ServeControl(far, from.keyTo(to.serverPublic())) }, far) {
		return
	}
	if _, err := near.Write(frame); err != nil {
		return
	}
	if !n.spawn(func() { _, _ = io.Copy(near, reader); near.Close() }, near) {
		return
	}
	_, _ = io.Copy(conn, near)
}

func (n *mesh) open(d *device) {
	n.t.Helper()
	if d.path == "" {
		d.path = filepath.Join(n.root, d.id, "private", "membership.json")
	}
	m, err := membership.Open(d.path, d.sender(), func(server string) (string, error) { return d.keyTo(server), nil }, n.dial(d), !n.off)
	if err != nil {
		n.t.Fatalf("open %s: %v", d.id, err)
	}
	m.SetRedemptionKeys(d.master, d.server)
	m.SetHooks(func(_ string, _ uint64, code string) {
		d.mu.Lock()
		defer d.mu.Unlock()
		d.told = append(d.told, code)
	}, func() bool { return true })
	m.SetDisconnect(func(public []string) {
		d.mu.Lock()
		defer d.mu.Unlock()
		d.dropped = append(d.dropped, public...)
	})
	stop := sync.OnceFunc(func() { m.Close() })
	d.mu.Lock()
	d.stop = stop
	d.mu.Unlock()
	n.set(func() {
		d.m = m
		if !slices.Contains(n.opened, d) {
			n.opened = append(n.opened, d)
		}
	})
	n.t.Cleanup(n.close)
}

func (n *mesh) run(d *device) {
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); d.m.Run(ctx) }()
	stop := sync.OnceFunc(func() { cancel(); <-done; d.m.Close() })
	d.mu.Lock()
	d.stop = stop
	d.mu.Unlock()
}

func (n *mesh) closed(d *device) []string {
	d.mu.Lock()
	defer d.mu.Unlock()
	return slices.Clone(d.dropped)
}

func (n *mesh) call(d *device, op string, params any) (json.RawMessage, error) {
	data, err := json.Marshal(params)
	if err != nil {
		n.t.Fatal(err)
	}
	return d.m.Execute(context.Background(), membership.Request{V: membership.ProtocolVersion, Op: op, RequestID: "local", Params: data})
}

func (n *mesh) must(d *device, op string, params any) json.RawMessage {
	n.t.Helper()
	data, err := n.call(d, op, params)
	if err != nil {
		n.t.Fatalf("%s %s: %v", d.id, op, err)
	}
	return data
}

func (n *mesh) network(devices ...*device) {
	n.t.Helper()
	members := []membership.Member{}
	for _, d := range devices {
		n.set(func() { n.devices[d.id] = d })
		n.order = append(n.order, d.id)
		n.open(d)
		members = append(members, d.member())
	}
	a := devices[0]
	pin := membership.Authority{Owner: "owner-" + a.id, DeviceID: a.id, MasterPublic: a.masterPublic(), ServerPublic: a.serverPublic(), Address: a.address, ControlPort: 7448}
	for _, d := range devices {
		p := membership.InitParams{OperationID: "init", TailnetID: org, Authority: pin, Migration: membership.Migration{Source: "new", Completed: true}, Members: []membership.Member{}}
		if d == a {
			p.Members = members
		}
		n.must(d, "membership-init", p)
		n.must(d, "roster-fetch", membership.FetchParams{TailnetID: org})
	}
}

func (n *mesh) put(d *device, rows ...row) rosterexchange.PutResult {
	n.t.Helper()
	p := rosterexchange.PutParams{TailnetID: org, Rows: append([]row{}, rows...)}
	if d.id == n.order[0] {
		p.Signer = owner.public()
	}
	var out rosterexchange.PutResult
	data := n.must(d, "signed-roster-put", p)
	if err := json.Unmarshal(data, &out); err != nil {
		n.t.Fatal(err)
	}
	return out
}

func (n *mesh) give(d *device, rows ...row) {
	n.t.Helper()
	manager := n.devices[n.order[0]]
	if d == manager {
		n.put(d, rows...)
		return
	}
	if n.list(d).Signer != nil {
		c, line := n.prove(manager, d, nil)
		if !strings.Contains(line, "roster-digest") {
			n.t.Fatalf("give %s: %s", d.id, line)
		}
		c.send("roster-push", map[string]any{"rows": rows, "addresses": map[string]string{}, "next": "", "changes": []row{}})
		if got := c.read(); got.Event != "roster-accepted" {
			n.t.Fatalf("give %s: %+v", d.id, got)
		}
		c.conn.Close()
		return
	}
	n.replace(d, rows...)
}

func (n *mesh) replace(d *device, rows ...row) {
	n.t.Helper()
	data, _ := json.Marshal(map[string]any{"schemaVersion": 1, "tailnets": map[string]any{org: map[string]any{
		"signer": owner.public(), "older": []string{}, "changes": []row{}, "offered": nil, "rows": append([]row{}, rows...), "proven": []row{}}}})
	d.stop()
	_ = os.Remove(d.path + ".signed-roster.copy")
	if err := os.WriteFile(d.path+".signed-roster", data, 0600); err != nil {
		n.t.Fatal(err)
	}
	n.open(d)
	n.must(d, "roster-fetch", membership.FetchParams{TailnetID: org})
}

func (d *device) lists() []string {
	return []string{d.path + ".signed-roster.copy", d.path + ".signed-roster"}
}

func (d *device) write(t *testing.T, data string) {
	t.Helper()
	for _, path := range d.lists() {
		if err := os.WriteFile(path, []byte(data), 0600); err != nil {
			t.Fatal(err)
		}
	}
}

func unnumbered(data []byte) string {
	return regexp.MustCompile(`"number":[0-9]+,`).ReplaceAllString(string(data), "")
}

func (n *mesh) list(d *device) rosterexchange.GetResult {
	n.t.Helper()
	var all rosterexchange.GetResult
	for after := ""; ; after = all.Next {
		var part rosterexchange.GetResult
		if err := json.Unmarshal(n.must(d, "signed-roster-get", rosterexchange.GetParams{TailnetID: org, After: after}), &part); err != nil {
			n.t.Fatal(err)
		}
		part.Rows = append(all.Rows, part.Rows...)
		all = part
		if all.Next == "" {
			return all
		}
	}
}

func (n *mesh) has(d *device, want row) bool {
	n.t.Helper()
	return slices.ContainsFunc(n.list(d).Rows, func(r row) bool { return string(r.Raw) == string(want.Raw) })
}

func (d *device) proofs() []string {
	var doc struct {
		Tailnets map[string]struct {
			Proven []struct{ ConnectionPublic string }
		}
	}
	data, err := os.ReadFile(d.path + ".signed-roster")
	if err != nil || json.Unmarshal(data, &doc) != nil {
		return nil
	}
	out := []string{}
	for _, p := range doc.Tailnets[org].Proven {
		out = append(out, p.ConnectionPublic)
	}
	return out
}

func (n *mesh) reaches(what string, limit time.Duration, ok func() bool) time.Duration {
	n.t.Helper()
	start := time.Now()
	for !ok() {
		if time.Since(start) >= limit {
			n.t.Fatalf("%s: not within %v", what, limit)
		}
		time.Sleep(100 * time.Millisecond)
	}
	return time.Since(start)
}

type talk struct {
	t      *testing.T
	conn   net.Conn
	reader *bufio.Reader
}

type frame struct {
	V         int             `json:"v"`
	Event     string          `json:"event"`
	RequestID string          `json:"requestId"`
	Op        string          `json:"op"`
	Data      json.RawMessage `json:"data"`
	Code      string          `json:"code"`
	Params    json.RawMessage `json:"params"`
}

func newTalk(t *testing.T, conn net.Conn) *talk { return &talk{t, conn, bufio.NewReader(conn)} }

func (n *mesh) talk(to *device, peer string) *talk {
	near, far := net.Pipe()
	n.track(near)
	n.spawn(func() { to.m.ServeControl(far, peer) }, far)
	n.t.Cleanup(func() { near.Close() })
	return newTalk(n.t, near)
}

func (c *talk) line() (string, error) {
	line, err := c.reader.ReadString('\n')
	return line, err
}

func (c *talk) read() frame {
	c.t.Helper()
	line, err := c.line()
	var f frame
	if err != nil || json.Unmarshal([]byte(line), &f) != nil {
		c.t.Fatalf("no reply: %v %q", err, line)
	}
	return f
}

func (c *talk) send(op string, params any) {
	c.t.Helper()
	if err := json.NewEncoder(c.conn).Encode(map[string]any{"v": 3, "op": op, "requestId": "q", "params": params}); err != nil {
		c.t.Fatal(err)
	}
}

func (c *talk) reply(to frame, event string, data any) error {
	return json.NewEncoder(c.conn).Encode(map[string]any{"v": 3, "event": event, "requestId": to.RequestID, "op": "roster-exchange", "data": data})
}

func hello(device string, own *row) map[string]any {
	out := map[string]any{"tailnetId": org, "deviceId": device}
	if own != nil {
		out["row"] = own
	}
	return out
}

func nonceOf(t *testing.T, f frame) [32]byte {
	t.Helper()
	var data struct{ Nonce []byte }
	if f.Event != "roster-challenge" || json.Unmarshal(f.Data, &data) != nil || len(data.Nonce) != 32 {
		t.Fatalf("no challenge: %+v", f)
	}
	return [32]byte(data.Nonce)
}

func answer(t *testing.T, from, to *device, nonce [32]byte) []byte {
	t.Helper()
	out, err := connproof.Prove(from.master, connproof.Exchange{Nonce: nonce, Org: org,
		ConnectingDevice: from.id, ConnectingMaster: from.masterPublic(), ConnectingServer: from.serverPublic(),
		AcceptingDevice: to.id, AcceptingMaster: to.masterPublic(), AcceptingServer: to.serverPublic(),
		ConnectionPublic: from.keyTo(to.serverPublic())})
	if err != nil {
		t.Fatal(err)
	}
	return out[:]
}

func (n *mesh) prove(from, to *device, own *row) (*talk, string) {
	n.t.Helper()
	c := n.talk(to, from.keyTo(to.serverPublic()))
	c.send("roster-exchange", hello(from.id, own))
	c.send("roster-proof", map[string]any{"answer": answer(n.t, from, to, nonceOf(n.t, c.read()))})
	line, err := c.line()
	if err != nil {
		n.t.Fatal(err)
	}
	return c, line
}

func answerNaming(t *testing.T, from, to *device, nonce [32]byte, connection string) []byte {
	t.Helper()
	var message []byte
	for _, field := range []string{connproof.Purpose, string(nonce[:]), org, from.id, from.masterPublic(), from.serverPublic(),
		to.id, to.masterPublic(), to.serverPublic(), connection} {
		message = binary.BigEndian.AppendUint32(message, uint32(len(field)))
		message = append(message, field...)
	}
	out, err := redeemproof.MAC(from.master, to.serverPublic(), nonce, connproof.Purpose, message)
	if err != nil {
		t.Fatal(err)
	}
	return out[:]
}
