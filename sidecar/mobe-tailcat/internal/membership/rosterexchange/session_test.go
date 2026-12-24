// The checks that have to be made in the same step as the change itself. No order of
// frames reaches the moment between the two, so these tests hand an update a session
// that stopped fitting. The rest is tested through real stores in rostertest.
//
// pinned is a membership store whose answers and connections the test controls. before
// runs with the number of each question for the organization, after the answer was made
// and before it is given, which is the last moment at which the answer can be outdated.
package rosterexchange

import (
	"context"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"net"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"testing/synctest"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/signedroster"
	"tailscale.com/types/key"
)

type nobody struct{}

func (nobody) Org(string) (Org, bool) { return Org{}, false }
func (nobody) Dial(context.Context, Org, Member) (net.Conn, error) {
	return nil, errOrg
}
func (nobody) Unknown(string) {}

func open(t *testing.T) *Exchange {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "private")
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	return Open(filepath.Join(dir, "list"), nobody{})
}

var private = ed25519.NewKeyFromSeed(make([]byte, 32))

func public() string {
	return base64.StdEncoding.EncodeToString(private.Public().(ed25519.PublicKey))
}

func member(device string) Member {
	return Member{Device: device, MasterPublic: key.NewNode().Public().String(), ServerPublic: key.NewNode().Public().String()}
}

func sign(m Member, state string, join, n int) Row {
	raw, _ := json.Marshal(map[string]any{"v": 1, "org": "root", "device": m.Device, "uid": nil, "deviceUid": nil, "signingPublic": nil,
		"masterPublic": m.MasterPublic, "serverPublic": m.ServerPublic, "spaces": []string{}, "state": state, "join": join, "n": n, "signer": public()})
	return Row{raw, ed25519.Sign(private, slices.Concat([]byte("mobe-org-roster-row-v1\x00"), raw))}
}

func begin(t *testing.T, x *Exchange, rows ...Row) {
	t.Helper()
	if err := x.apply("root", nil, func(l *list) error { l.adopt(public(), nil, rows, "root"); return nil }); err != nil {
		t.Fatal(err)
	}
}

func (x *Exchange) offers(s *session, row Row) error {
	return x.apply("root", s, func(l *list) error { l.merge([]Row{row}); return nil })
}

func TestUpdateRefusesASessionThatNoLongerFits(t *testing.T) {
	news := sign(member("news"), signedroster.StateActive, 1, 1)
	for name, dialed := range map[string]bool{"accepted": false, "dialed": true} {
		for change, next := range map[string]func(Member) Row{
			"removed":      func(m Member) Row { return sign(m, signedroster.StateDeviceRemoved, 1, 2) },
			"joined again": func(m Member) Row { return sign(m, signedroster.StateActive, 2, 2) },
			"another key":  func(m Member) Row { return sign(member(m.Device), signedroster.StateActive, 1, 2) },
			"nothing":      nil,
		} {
			t.Run(name+" "+change, func(t *testing.T) {
				x, peer := open(t), member("peer")
				begin(t, x, sign(peer, signedroster.StateActive, 1, 1))
				near, far := net.Pipe()
				defer far.Close()
				s := &session{org: "root", conn: near}
				if dialed {
					s.dialed, s.peer.Device = &peer, peer.Device
				}
				if _, ok := x.store.enter(s); !ok {
					t.Fatal("control: the session fits")
				}
				if !dialed {
					s.peer = proven{peer.Device, 1, peer.MasterPublic, peer.ServerPublic, key.NewNode().Public().String()}
					if err := x.apply("root", nil, func(l *list) error { l.proven[peer.Device] = s.peer; return nil }); err != nil {
						t.Fatal(err)
					}
				}
				if next != nil {
					if err := x.offers(nil, next(peer)); err != nil {
						t.Fatal(err)
					}
				}
				err := x.offers(s, news)
				l, _ := x.store.get("root")
				_, came := l.rows.Row("news")
				_, fits := x.store.view(s)
				_, registered := x.store.sessions[s]
				if want := next == nil; (err == nil) != want || came != want || fits != want || registered != want {
					t.Errorf("update %v, row merged %v, page allowed %v, connection open %v; want %v", err, came, fits, registered, want)
				}
			})
		}
	}
}

func TestForgottenListIsNotTheNextOne(t *testing.T) {
	x, peer := open(t), member("peer")
	begin(t, x, sign(peer, signedroster.StateActive, 1, 1))
	near, far := net.Pipe()
	defer far.Close()
	s := &session{org: "root", conn: near, dialed: &peer, peer: proven{Device: peer.Device}}
	x.store.enter(s)
	if err := x.Keep(func(string) bool { return false }); err != nil {
		t.Fatal(err)
	}
	news := sign(member("news"), signedroster.StateActive, 1, 1)
	if err := x.offers(s, news); err == nil {
		t.Error("a peer made a list")
	}
	if len(x.store.orgs()) != 0 {
		t.Error("a list is back")
	}
	begin(t, x, sign(peer, signedroster.StateActive, 1, 1))
	if err := x.offers(s, news); err == nil {
		t.Error("a connection of the forgotten list changed the next one")
	}
}

type pinned struct {
	org    Org
	asked  int
	before func(question int)
	serve  func(net.Conn)
}

func (p *pinned) Org(string) (Org, bool) {
	org := p.org
	p.asked++
	p.before(p.asked)
	return org, true
}

func (p *pinned) Dial(context.Context, Org, Member) (net.Conn, error) {
	p.before(0)
	near, far := net.Pipe()
	go p.serve(far)
	return near, nil
}

func (*pinned) Unknown(string) {}

func TestNoKeyOfTheEarlierManagingDeviceAfterARelease(t *testing.T) {
	earlier, later, self := member("earlier"), member("later"), member("self")
	earlier.Address = "somewhere"
	rows := []Row{sign(earlier, signedroster.StateActive, 1, 1), sign(self, signedroster.StateActive, 1, 1)}
	theirs, _ := signedroster.NewList("root").Merge(signed(rows), []string{public()})
	name := public()
	for had, start := range map[string]func(*testing.T, *Exchange){
		"a key":  func(t *testing.T, x *Exchange) { begin(t, x) },
		"no key": func(t *testing.T, x *Exchange) { _ = x.apply("root", nil, func(*list) error { return nil }) },
	} {
		for moment := -1; moment <= 6; moment++ {
			x := open(t)
			start(t, x)
			released := false
			p := &pinned{org: Org{ID: "root", Self: self, Master: key.NewNode(), Server: key.NewNode(), Manager: earlier, Sole: true, Members: []Member{earlier, later}}}
			p.before = func(question int) {
				if question == moment && !released {
					released = true
					p.org.Manager = later
					if err := x.Release("root"); err != nil {
						t.Error(err)
					}
				}
			}
			p.serve = func(conn net.Conn) {
				defer conn.Close()
				l := newLink(conn, "", nil)
				for {
					var r request
					if l.read(&r) != nil {
						return
					}
					l.id = r.RequestID
					switch r.Op {
					case "roster-exchange":
						_ = l.tell(challengeEvent, challenge{make([]byte, 32)})
					case "roster-proof":
						_ = l.tell(digestEvent, digest{(list{rows: theirs}).digest(), &name, []Row{}})
					case "roster-pull":
						_ = l.tell(pageEvent, page{rows, map[string]string{}, ""})
					default:
						_ = l.tell(acceptedEvent, struct{}{})
					}
				}
			}
			x.host = p
			x.attempt(t.Context(), p.org, earlier)
			l, _ := x.store.get("root")
			if want := !released; (l.signer != "") != want || moment < 0 && len(l.rows.Rows()) != 2 {
				t.Errorf("%s, released at %d (%v): key %q, %d rows", had, moment, released, l.signer, len(l.rows.Rows()))
			}
			if released {
				x.attempt(t.Context(), p.org, earlier)
				l, _ = x.store.get("root")
				x.attempt(t.Context(), p.org, later)
				if next, _ := x.store.get("root"); l.signer != "" || next.signer != name || len(next.rows.Rows()) != 2 {
					t.Errorf("%s, released at %d: key %q from the earlier device, %q from the later one", had, moment, l.signer, next.signer)
				}
			}
			if moment >= 0 && moment <= 2 && !released {
				t.Errorf("control: %s: moment %d did not come", had, moment)
			}
		}
	}
}

func TestSubmittedKeyDoesNotOutliveARelease(t *testing.T) {
	self := member("self")
	x := open(t)
	begin(t, x, sign(self, signedroster.StateActive, 1, 1))
	x.host = &pinned{org: Org{ID: "root", Self: self, Manager: self, Sole: true}, before: func(question int) {
		if question == 1 {
			if err := x.Release("root"); err != nil {
				t.Error(err)
			}
		}
	}}
	params, _ := json.Marshal(PutParams{TailnetID: "root", Signer: public(), Rows: []Row{}})
	if _, err := x.Local("signed-roster-put", params); err != errOrg {
		t.Errorf("submitted while the key was taken away: %v", err)
	}
	if l, _ := x.store.get("root"); l.signer != "" || len(l.rows.Rows()) != 1 {
		t.Errorf("key %q, %d rows", l.signer, len(l.rows.Rows()))
	}
}

func TestReleaseThatCannotBeWrittenIsAnError(t *testing.T) {
	x := open(t)
	begin(t, x)
	dir := filepath.Dir(x.store.path)
	t.Cleanup(func() { _ = os.Chmod(dir, 0700) })
	if err := os.Chmod(dir, 0500); err != nil {
		t.Fatal(err)
	}
	for range 2 {
		if err := x.Release("root"); err != errStore {
			t.Errorf("the key is still on disk and release reported %v", err)
		}
	}
	if err := os.Chmod(dir, 0700); err != nil {
		t.Fatal(err)
	}
	if err := x.Release("root"); err != nil {
		t.Fatal(err)
	}
	if l, known := load(x.store.path).get("root"); !known || l.signer != "" {
		t.Errorf("after a restart: list %v, key %q", known, l.signer)
	}
}

func TestLeftoverThatCannotBeDeletedIsNotUsed(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		x, peer := open(t), member("peer")
		path, dir := x.store.path, filepath.Dir(x.store.path)
		proof := proven{peer.Device, 1, peer.MasterPublic, peer.ServerPublic, key.NewNode().Public().String()}
		begin(t, x, sign(peer, signedroster.StateActive, 1, 1))
		if err := x.apply("root", nil, func(l *list) error { l.proven[peer.Device] = proof; return nil }); err != nil {
			t.Fatal(err)
		}
		left := func(what string, want bool) {
			t.Helper()
			l, _ := load(path).get("root")
			if on := l.recognizes(peer.Device, proof.ConnectionPublic); on != want {
				t.Errorf("%s: the old proof is in the file: %v", what, on)
			}
			if x.Proved("root", peer.Device, peer.MasterPublic, peer.ServerPublic, proof.ConnectionPublic) {
				t.Errorf("%s: the old proof is used", what)
			}
		}
		blocked := func() {
			t.Helper()
			x = Open(path, nobody{})
			if err := os.Chmod(dir, 0500); err != nil {
				t.Fatal(err)
			}
			if err := x.Clean(func(string) bool { return false }); err == nil {
				t.Fatal("control: the write fails")
			}
		}
		free := func() {
			t.Helper()
			if err := os.Chmod(dir, 0700); err != nil {
				t.Fatal(err)
			}
		}
		t.Cleanup(func() { _ = os.Chmod(dir, 0700) })
		content, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}

		blocked()
		left("after the start", true)
		if x.Keep(func(org string) bool { return org != "root" }) == nil {
			t.Error("the organization could come back while its old list is in the file")
		}
		if x.apply("root", nil, func(*list) error { return nil }) == nil {
			t.Error("control: this write fails too")
		}
		left("after another failed write", true)
		free()
		if err := x.apply("root", nil, func(*list) error { return nil }); err != nil {
			t.Fatal(err)
		}
		if l, known := x.store.get("root"); !known || l.signer != "" || len(l.rows.Rows()) != 0 {
			t.Errorf("the new list began with key %q and %d rows", l.signer, len(l.rows.Rows()))
		}
		left("after the new list", false)

		if err := os.WriteFile(path, content, 0600); err != nil {
			t.Fatal(err)
		}
		blocked()
		ctx, cancel := context.WithCancel(t.Context())
		done := make(chan struct{})
		go func() { defer close(done); x.Run(ctx) }()
		time.Sleep(interval + 5*time.Second)
		left("while it cannot be written", true)
		free()
		time.Sleep(interval + 5*time.Second)
		left("a minute later", false)
		cancel()
		<-done
	})
}

func TestFirstFrameCounts(t *testing.T) {
	if l := newLink(nil, "q", []byte("12345")); l.frames != 1 || l.bytes != 6 {
		t.Errorf("%d frames, %d bytes", l.frames, l.bytes)
	}
}

func TestLimitsHoldTheLargestListBothWays(t *testing.T) {
	row, _ := json.Marshal([]any{Row{make([]byte, signedroster.MaxRow), make([]byte, 64)}, strings.Repeat("d", signedroster.MaxText), strings.Repeat("a", 2048)})
	pages := (1024 + pageLimit/len(row) - 1) / (pageLimit / len(row))
	if 2*(1024*len(row)+pages*(frameLimit-pageLimit)) > mostBytes || 4*pages+4 > mostFrames {
		t.Errorf("%d bytes a row, %d pages: the limits are too small", len(row), pages)
	}
	near, far := net.Pipe()
	defer near.Close()
	defer far.Close()
	l := newLink(near, "q", nil)
	l.bytes = mostBytes
	if l.tell(challengeEvent, challenge{make([]byte, 32)}) == nil {
		t.Error("sent more than one connection may carry")
	}
	go func() { _, _ = far.Write([]byte("{}\n")) }()
	if l.read(&struct{}{}) == nil {
		t.Error("read more than one connection may carry")
	}
}
