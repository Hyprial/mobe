// The checks that have to be made in the same step as the change itself. No order of
// frames reaches the moment between the two, so these tests hand an update a session
// that stopped fitting. The rest is tested through real stores in rostertest.
//
// pinned is a membership store whose answers and connections the test controls. before
// runs with the number of each question for the organization, after the answer was made
// and before it is given, which is the last moment at which the answer can be outdated.
// With late set its connections stay open until the test ends them: after a release or a
// drop the closing is left to a goroutine that may run at any later time.
//
// unreadable makes the reading of one file fail while the file itself is as it should be,
// which no file mode does.
package rosterexchange

import (
	"bufio"
	"bytes"
	"context"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"testing"
	"testing/synctest"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/connproof"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/signedroster"
	"tailscale.com/types/key"
)

type nobody struct{}

func (nobody) Org(string) (Org, bool) { return Org{}, false }
func (nobody) Dial(context.Context, Org, Member) (net.Conn, error) {
	return nil, errOrg
}
func (nobody) Unknown(string)   {}
func (nobody) Changed(string)   {}
func (nobody) Joined() []string { return nil }

func both(path string) []string { return []string{path + copySuffix, path} }

func unnumbered(data []byte) string {
	return regexp.MustCompile(`"number":[0-9]+,`).ReplaceAllString(string(data), "")
}

func open(t *testing.T) *Exchange {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "private")
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	return Open(filepath.Join(dir, "list"), nobody{}, true)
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

type held struct {
	net.Conn
	began, end chan struct{}
}

func (h held) Close() error {
	close(h.began)
	<-h.end
	return h.Conn.Close()
}

func TestNothingIsTakenUntilTheConnectionIsClosed(t *testing.T) {
	for name, change := range map[string]func(*Exchange) error{
		"pinned again": func(x *Exchange) error { return x.Release("root") },
		"forgotten":    func(x *Exchange) error { return x.Drop("root", false) },
	} {
		for side, dialed := range map[string]bool{"accepted": false, "dialed": true} {
			t.Run(name+" "+side, func(t *testing.T) {
				x, peer := open(t), member("peer")
				begin(t, x, sign(peer, signedroster.StateActive, 1, 1))
				near, far := net.Pipe()
				conn := held{near, make(chan struct{}), make(chan struct{})}
				s := &session{org: "root", conn: conn}
				if dialed {
					s.dialed, s.peer.Device = &peer, peer.Device
				}
				x.store.enter(s)
				if !dialed {
					s.peer = proven{peer.Device, 1, peer.MasterPublic, peer.ServerPublic, key.NewNode().Public().String()}
					if err := x.apply("root", nil, func(l *list) error { l.proven[peer.Device] = s.peer; return nil }); err != nil {
						t.Fatal(err)
					}
				}
				if _, fits := x.store.view(s); !fits {
					t.Fatal("control: the session fits")
				}
				done := make(chan error, 1)
				go func() { done <- change(x) }()
				late := time.After(5 * time.Second)
				select {
				case <-conn.began:
				case <-late:
					t.Fatal("nobody closes the connection")
				}
				select {
				case err := <-done:
					if err != nil {
						t.Fatal(err)
					}
				case <-late:
					t.Fatal("the change waits until the connection is closed")
				}
				news := sign(member("news"), signedroster.StateActive, 1, 1)
				row := x.offers(s, news)
				first := x.apply("root", s, func(l *list) error { l.adopt(public(), nil, []Row{news}, "root"); return nil })
				l, _ := x.store.get("root")
				_, came := l.rows.Row("news")
				_, fits := x.store.view(s)
				if row == nil || first == nil || came || l.signer != "" || fits || x.store.sessions[s] {
					t.Errorf("row %v, key %v, merged %v, signer %q, page allowed %v, registered %v", row, first, came, l.signer, fits, x.store.sessions[s])
				}
				close(conn.end)
				if _, err := far.Read(make([]byte, 1)); err != io.EOF {
					t.Errorf("the connection was not closed: %v", err)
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
	if err := x.Drop("root", false); err != nil {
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
	closed bool
	late   []net.Conn
}

type unclosed struct{ net.Conn }

func (unclosed) Close() error { return nil }

func (p *pinned) Org(string) (Org, bool) {
	org, open := p.org, !p.closed
	p.asked++
	p.before(p.asked)
	return org, open
}

func (p *pinned) Dial(context.Context, Org, Member) (net.Conn, error) {
	p.before(0)
	near, far := net.Pipe()
	go p.serve(far)
	if p.late != nil {
		p.late = append(p.late, near)
		return unclosed{near}, nil
	}
	return near, nil
}

func (*pinned) Unknown(string)   {}
func (*pinned) Changed(string)   {}
func (*pinned) Joined() []string { return nil }

func TestNoKeyOfTheEarlierManagingDeviceAfterARelease(t *testing.T) {
	earlier, later, self, master := member("earlier"), member("later"), member("self"), key.NewNode()
	self.MasterPublic = master.Public().String()
	earlier.Address = "somewhere"
	rows := []Row{sign(earlier, signedroster.StateActive, 1, 1), sign(self, signedroster.StateActive, 1, 1)}
	theirs, _ := signedroster.NewList("root").Merge(signed(rows), []string{public()})
	name := public()
	for had, start := range map[string]func(*testing.T, *Exchange){
		"a key":  func(t *testing.T, x *Exchange) { begin(t, x) },
		"no key": func(t *testing.T, x *Exchange) { _ = x.apply("root", nil, func(*list) error { return nil }) },
	} {
		for moment := -1; moment <= 13; moment++ {
			moment, late, had := moment%7, moment >= 7, had
			x := open(t)
			start(t, x)
			released := false
			p := &pinned{org: Org{ID: "root", Self: self, Master: master, Server: key.NewNode(), Manager: earlier, Managers: []string{"earlier"}, Members: []Member{earlier, later}}}
			if late {
				p.late, had = []net.Conn{}, had+", closed late"
			}
			p.before = func(question int) {
				if question == moment && !released {
					released = true
					p.org.Manager, p.org.Managers = later, []string{"later"}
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
						_ = l.tell(challengeEvent, challenge{bytes.Repeat([]byte{1}, 32)})
					case "roster-proof":
						_ = l.tell(digestEvent, digest{Digest: (list{rows: theirs}).digest(), Signer: &name, Changes: []Row{}})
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
			for _, conn := range p.late {
				conn.Close()
			}
			if moment >= 0 && moment <= 2 && !released {
				t.Errorf("control: %s: moment %d did not come", had, moment)
			}
		}
	}
}

func TestLastPageIsNotSentAfterARelease(t *testing.T) {
	for moment := range 3 {
		x, self, peer := open(t), member("self"), member("peer")
		begin(t, x, sign(self, signedroster.StateActive, 1, 1), sign(peer, signedroster.StateActive, 1, 1))
		near, far := net.Pipe()
		s := &session{org: "root", conn: near}
		x.store.enter(s)
		s.peer = proven{peer.Device, 1, peer.MasterPublic, peer.ServerPublic, key.NewNode().Public().String()}
		if err := x.apply("root", nil, func(l *list) error { l.proven[peer.Device] = s.peer; return nil }); err != nil {
			t.Fatal(err)
		}
		released := false
		x.host = &pinned{org: Org{ID: "root", Self: self, Members: []Member{peer}}, before: func(question int) {
			if question == moment {
				released = true
				if err := x.Release("root"); err != nil {
					t.Error(err)
				}
			}
		}}
		sent := make(chan int, 1)
		go func() {
			data, _ := io.ReadAll(far)
			sent <- len(data)
		}()
		err := x.serve(newLink(near, "q", nil), s, request{V: Version, Op: "roster-pull", RequestID: "q", Params: []byte(`{"after":""}`)})
		near.Close()
		if size := <-sent; released != (moment > 0) || (err != nil) != released || (size == 0) != released {
			t.Errorf("released at %d (%v): %d bytes sent, %v", moment, released, size, err)
		}
	}
}

func TestEmptyListsAreNotWrittenAsNull(t *testing.T) {
	x, self, peer := open(t), member("self"), member("peer")
	if err := x.apply("root", nil, func(*list) error { return nil }); err != nil {
		t.Fatal(err)
	}
	empty := `{"schemaVersion":1,"tailnets":{"root":{"signer":null,"older":[],"changes":[],"offered":null,"rows":[],"proven":[]}}}`
	if data, err := os.ReadFile(x.store.path); err != nil || unnumbered(data) != empty {
		t.Errorf("a list with nothing in it: %s %v", data, err)
	}
	if again := load(x.store.path); again.damaged || len(again.lists) != 1 {
		t.Error("it cannot be read after a restart")
	}
	begin(t, x, sign(self, signedroster.StateActive, 1, 1), sign(peer, signedroster.StateActive, 1, 1))
	if data, err := os.ReadFile(x.store.path); err != nil || !strings.Contains(string(data), `"older":[],"changes":[]`) {
		t.Errorf("a list with a first key: %s %v", data, err)
	}
	again := load(x.store.path)
	if l, _ := again.get("root"); again.damaged || l.signer != public() || len(l.rows.Rows()) != 2 {
		t.Errorf("after a restart: damaged %v, key %q, %d rows", again.damaged, l.signer, len(l.rows.Rows()))
	}
	x.host = &pinned{org: Org{ID: "root", Self: self, Members: []Member{peer}}, before: func(int) {}}
	for event, say := range map[string]func(*link, *session){
		digestEvent:   func(l *link, s *session) { x.share(l, s) },
		"roster-push": func(l *link, s *session) { _ = x.give(l, s, nil) },
	} {
		near, far := net.Pipe()
		s := &session{org: "root", conn: near, dialed: &peer, peer: proven{Device: peer.Device}}
		x.store.enter(s)
		done := make(chan struct{})
		go func() { defer close(done); say(newLink(near, "q", nil), s) }()
		line, err := bufio.NewReader(far).ReadString('\n')
		if err != nil || !strings.Contains(line, `"`+event+`"`) || !strings.Contains(line, `"changes":[]`) {
			t.Errorf("%s: %s %v", event, line, err)
		}
		far.Close()
		<-done
	}
}

func (x *Exchange) submitted(t *testing.T, p PutParams) error {
	t.Helper()
	p.TailnetID, p.Rows = "root", append([]Row{}, p.Rows...)
	params, _ := json.Marshal(p)
	_, err := x.Local("signed-roster-put", params)
	return err
}

func TestSubmissionAskedBeforeAChangeIsNotWritten(t *testing.T) {
	self := member("self")
	own := sign(self, signedroster.StateActive, 1, 1)
	for name, change := range map[string]func(*Exchange) error{
		"pinned again": func(x *Exchange) error { return x.Release("root") },
		"forgotten":    func(x *Exchange) error { return x.Drop("root", false) },
	} {
		for had, start := range map[string]func(*testing.T, *Exchange){
			"no list": func(*testing.T, *Exchange) {},
			"a list":  func(t *testing.T, x *Exchange) { begin(t, x, own) },
		} {
			for by, p := range map[string]PutParams{"managing device": {Signer: public(), Rows: []Row{own}}, "member": {}} {
				for _, fails := range []bool{false, true} {
					if fails && had == "no list" {
						continue
					}
					t.Run(strings.Join([]string{name, had, by, map[bool]string{true: "failed", false: "done"}[fails]}, " "), func(t *testing.T) {
						x := open(t)
						start(t, x)
						dir, turn := filepath.Dir(x.store.path), x.store.turn()
						t.Cleanup(func() { _ = os.Chmod(dir, 0700) })
						paused := false
						x.host = &pinned{org: Org{ID: "root", Self: self, Manager: self, Managers: []string{"self"}}, before: func(question int) {
							if question != 1 {
								return
							}
							paused = true
							if fails && os.Chmod(dir, 0500) != nil {
								t.Error("no obstacle")
							}
							if err := change(x); (err != nil) != fails {
								t.Errorf("control: the change in between: %v", err)
							}
							_ = os.Chmod(dir, 0700)
						}}
						if err := x.submitted(t, p); err != errOrg || !paused || x.store.turn() == turn {
							t.Errorf("paused %v, submitted: %v", paused, err)
						}
						l, known := load(x.store.path).get("root")
						if want := had == "a list" && (fails || name == "pinned again"); known != want || !fails && l.signer != "" {
							t.Errorf("after a crash: list %v, want %v, key %q", known, want, l.signer)
						}
						if x.host = (&pinned{org: Org{ID: "root", Self: self, Manager: self, Managers: []string{"self"}}, before: func(int) {}}); x.submitted(t, p) != nil {
							t.Error("control: the next submission counts")
						}
					})
				}
			}
		}
	}
}

func TestRowsStayWhenPinnedAgainRightAfterASubmission(t *testing.T) {
	self, peer := member("self"), member("peer")
	x := open(t)
	begin(t, x, sign(self, signedroster.StateActive, 1, 1), sign(peer, signedroster.StateActive, 1, 1))
	proof := proven{peer.Device, 1, peer.MasterPublic, peer.ServerPublic, key.NewNode().Public().String()}
	if err := x.apply("root", nil, func(l *list) error { l.proven[peer.Device] = proof; return nil }); err != nil {
		t.Fatal(err)
	}
	host := &pinned{org: Org{ID: "root", Self: self, Manager: self, Managers: []string{"self"}}}
	host.before = func(question int) {
		if question != 2 {
			return
		}
		if l, _ := load(x.store.path).get("root"); len(l.rows.Rows()) != 3 {
			t.Error("control: the submission is written")
		}
		host.closed = true
		if err := x.Release("root"); err != nil {
			t.Error(err)
		}
	}
	x.host = host
	if err := x.submitted(t, PutParams{Signer: public(), Rows: []Row{sign(member("news"), signedroster.StateActive, 1, 1)}}); err != nil || !host.closed {
		t.Errorf("paused %v, submitted: %v", host.closed, err)
	}
	if l, _ := load(x.store.path).get("root"); l.signer != "" || len(l.rows.Rows()) != 3 || !l.recognizes(peer.Device, proof.ConnectionPublic) {
		t.Errorf("key %q, %d rows, %d proofs", l.signer, len(l.rows.Rows()), len(l.proven))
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
			x = Open(path, nobody{}, true)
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
		if x.Drop("root", true) == nil {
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

		for _, each := range both(path) {
			if err := os.WriteFile(each, content, 0600); err != nil {
				t.Fatal(err)
			}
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

func TestLeftoverInAFileThatCannotBeRead(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		x := open(t)
		begin(t, x, sign(member("peer"), signedroster.StateActive, 1, 1))
		path, dir := x.store.path, filepath.Dir(x.store.path)
		t.Cleanup(func() { _ = os.Chmod(dir, 0700) })
		x = Open(path, nobody{}, true)
		if os.Chmod(path+copySuffix, 0400) != nil || os.Chmod(path, 0400) != nil || os.Chmod(dir, 0500) != nil {
			t.Fatal("no obstacle")
		}
		if x.Clean(func(string) bool { return false }) == nil || !x.Damaged() {
			t.Fatal("control: neither written nor read")
		}
		if err := x.Drop("root", true); err != errStore {
			t.Errorf("the organization could come back: %v", err)
		}
		if err := x.Drop("other", false); err != nil {
			t.Errorf("another one could not be forgotten: %v", err)
		}
		ctx, cancel := context.WithCancel(t.Context())
		done := make(chan struct{})
		go func() { defer close(done); x.Run(ctx) }()
		time.Sleep(interval + 5*time.Second)
		if !x.Damaged() {
			t.Error("control: still damaged")
		}
		if os.Chmod(dir, 0700) != nil || os.Chmod(path+copySuffix, 0600) != nil || os.Chmod(path, 0600) != nil {
			t.Fatal("control: the file is whole again")
		}
		time.Sleep(interval + 5*time.Second)
		if data, _ := os.ReadFile(path); x.Damaged() || len(x.store.orgs()) != 0 || unnumbered(data) != `{"schemaVersion":1,"tailnets":{}}` {
			t.Errorf("a minute later: damaged %v, lists %v, file %s", x.Damaged(), x.store.orgs(), data)
		}
		cancel()
		<-done
		if err := x.Drop("root", true); err != nil {
			t.Errorf("the organization cannot come back: %v", err)
		}
	})
}

func TestAnswerToTheDaemonIsOneState(t *testing.T) {
	x, self, peer := open(t), member("self"), member("peer")
	begin(t, x, sign(peer, signedroster.StateActive, 1, 1))
	dir := filepath.Dir(x.store.path)
	t.Cleanup(func() { _ = os.Chmod(dir, 0700) })
	x.host = &pinned{org: Org{ID: "root", Self: self, Manager: self}, before: func(int) {
		for _, path := range both(x.store.path) {
			if err := os.WriteFile(path, []byte("{"), 0600); err != nil {
				t.Fatal(err)
			}
		}
		if err := os.Chmod(dir, 0500); err != nil {
			t.Fatal(err)
		}
		if _, err := x.store.commit(x.store.lists); err == nil || !x.Damaged() {
			t.Fatal("control: the list became damaged")
		}
	}}
	params, _ := json.Marshal(GetParams{TailnetID: "root"})
	data, err := x.read(params)
	var got GetResult
	if err == nil && (json.Unmarshal(data, &got) != nil || len(got.Rows) != 1 || got.Signer == nil) {
		t.Errorf("neither the list nor an error: %s", data)
	}
}

func unreadable(t *testing.T, bad string) (free func()) {
	t.Helper()
	readFile = func(path string) ([]byte, error) {
		if path == bad {
			return nil, &os.PathError{Op: "read", Path: path, Err: errors.New("input/output error")}
		}
		return os.ReadFile(path)
	}
	free = func() { readFile = os.ReadFile }
	t.Cleanup(free)
	return free
}

func TestOneOfTheTwoCannotBeReadForAMoment(t *testing.T) {
	for i, name := range []string{"the copy", "the file"} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				x, self, peer := open(t), member("self"), member("peer")
				begin(t, x, sign(self, signedroster.StateActive, 1, 1), sign(peer, signedroster.StateActive, 1, 1))
				paths := both(x.store.path)
				bad, other := paths[i], paths[1-i]
				older, err := os.ReadFile(other)
				if err != nil {
					t.Fatal(err)
				}
				time.Sleep(time.Second)
				if err := x.offers(nil, sign(peer, signedroster.StateDeviceRemoved, 1, 2)); err != nil {
					t.Fatal(err)
				}
				newer, err := os.ReadFile(bad)
				if err != nil || bytes.Equal(newer, older) || os.WriteFile(other, older, 0600) != nil {
					t.Fatalf("control: two different contents: %v", err)
				}
				admits := func() bool { return x.View("root", self, false, true, nil).Admits(Peer{Member: peer}, true) }
				same := func(path string, want []byte) {
					t.Helper()
					if data, _ := os.ReadFile(path); !bytes.Equal(data, want) {
						t.Errorf("%s has other content", filepath.Base(path))
					}
				}
				free := unreadable(t, bad)
				x = Open(x.store.path, nobody{}, true)
				if err := x.Clean(func(string) bool { return true }); err != nil {
					t.Error(err)
				}
				for range 3 {
					x.settle(x.store.tidy(nil))
					if admits() {
						t.Error("admitted before the newer content was read")
					}
					same(bad, newer)
					same(other, older)
					time.Sleep(slowest)
				}
				free()
				x.settle(x.store.tidy(nil))
				if admits() || !x.View("root", self, false, true, nil).Removed(peer.Device) || x.Damaged() {
					t.Errorf("admits %v, damaged %v: the removal is not used", admits(), x.Damaged())
				}
				same(bad, newer)
				same(other, newer)
				if kept, _ := filepath.Glob(x.store.path + "*.damaged-*"); len(kept) != 0 {
					t.Errorf("moved aside: %v", kept)
				}
			})
		})
	}
}

func TestRefusalIsStoredLater(t *testing.T) {
	for name, stop := range map[string]func(x *Exchange, dir string, mode os.FileMode) error{
		"it could not be written": func(_ *Exchange, dir string, mode os.FileMode) error {
			return os.Chmod(dir, mode|0100)
		},
		"the file could not be read": func(x *Exchange, _ string, mode os.FileMode) error {
			for _, path := range both(x.store.path) {
				if err := os.Chmod(path, mode&0600); err != nil {
					return err
				}
			}
			return nil
		},
	} {
		for end, accepted := range map[string]bool{"": false, " and it ended": true} {
			t.Run(name+end, func(t *testing.T) {
				synctest.Test(t, func(t *testing.T) {
					x, self, peer := open(t), member("self"), member("peer")
					begin(t, x, sign(self, signedroster.StateActive, 1, 1), sign(peer, signedroster.StateActive, 1, 1))
					dir := filepath.Dir(x.store.path)
					t.Cleanup(func() { _ = os.Chmod(dir, 0700) })
					admits := func() bool { return x.View("root", self, false, true, nil).Admits(Peer{Member: peer}, true) }
					if !admits() {
						t.Fatal("control: admitted with the lease")
					}
					if err := stop(x, dir, 0400); err != nil {
						t.Fatal(err)
					}
					if name == "the file could not be read" {
						x = Open(x.store.path, nobody{}, true)
					}
					x.Refused("root")
					if admits() {
						t.Error("admitted right after the refusal")
					}
					if err := stop(x, dir, 0700); err != nil {
						t.Fatal(err)
					}
					if accepted {
						x.Renewed("root", "manager")
					}
					time.Sleep(interval + time.Second)
					x.settle(x.store.tidy(nil))
					if admits() != accepted {
						t.Errorf("a minute later: admits %v", admits())
					}
					x = Open(x.store.path, nobody{}, true)
					if x.Damaged() || admits() != accepted {
						t.Errorf("after a restart: damaged %v, admits %v", x.Damaged(), admits())
					}
				})
			})
		}
	}
}

func TestForgottenWhileTheFileCannotBeRead(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		x := open(t)
		begin(t, x)
		path := x.store.path
		for _, each := range both(path) {
			if err := os.Chmod(each, 0400); err != nil {
				t.Fatal(err)
			}
		}
		x = Open(path, nobody{}, true)
		if err := x.Drop("root", false); err != nil || !x.Damaged() {
			t.Fatalf("damaged %v, forgotten: %v", x.Damaged(), err)
		}
		for _, each := range both(path) {
			if err := os.Chmod(each, 0600); err != nil {
				t.Fatal(err)
			}
		}
		x.settle(x.store.tidy(nil))
		if data, _ := os.ReadFile(path); x.Damaged() || len(x.store.orgs()) != 0 || unnumbered(data) != `{"schemaVersion":1,"tailnets":{}}` {
			t.Errorf("damaged %v, lists %v, file %s", x.Damaged(), x.store.orgs(), data)
		}
	})
}

func TestFirstFrameCounts(t *testing.T) {
	master, server := key.NewNode(), key.NewNode()
	derived, err := keys.DeriveClientPrivate(master, server.Public())
	if err != nil {
		t.Fatal(err)
	}
	connection := derived.Public().String()
	peer, self := member("peer"), member("self")
	peer.MasterPublic, self.ServerPublic = master.Public().String(), server.Public().String()
	x := open(t)
	begin(t, x, sign(peer, signedroster.StateActive, 1, 1))
	host := &pinned{org: Org{ID: "root", Self: self, Server: server}, before: func(int) {}}
	x.host = host
	params, _ := json.Marshal(hello{TailnetID: "root", DeviceID: peer.Device})
	first, _ := json.Marshal(request{V: Version, Op: "roster-exchange", RequestID: "q", Params: params})
	near, far := net.Pipe()
	defer near.Close()
	done := make(chan struct{})
	go func() {
		defer close(done)
		defer far.Close()
		x.Serve(far, first, connection, time.Now().Add(time.Minute))
	}()
	l := newLink(near, "q", nil)
	var asked challenge
	if r, err := l.answer(); err != nil || r.is(challengeEvent, &asked) != nil {
		t.Fatalf("control: no challenge: %v", err)
	}
	answer, err := connproof.Prove(master, connproof.Exchange{Nonce: [32]byte(asked.Nonce), Org: "root",
		ConnectingDevice: peer.Device, ConnectingMaster: peer.MasterPublic, ConnectingServer: peer.ServerPublic,
		AcceptingDevice: self.Device, AcceptingMaster: self.MasterPublic, AcceptingServer: self.ServerPublic, ConnectionPublic: connection})
	if err != nil {
		t.Fatal(err)
	}
	if err := l.call(request{Op: "roster-proof"}, proof{answer[:]}, digestEvent, &digest{}); err != nil {
		t.Fatal(err)
	}
	pages := 0
	for l.call(request{Op: "roster-pull"}, pull{}, pageEvent, &page{}) == nil {
		pages++
		l.frames = 0
	}
	<-done
	if pages != 254 || host.asked != 2*pages+2 {
		t.Errorf("%d pages, asked %d times: the request after the last page was still read", pages, host.asked)
	}
}

func TestNobodyElseIsThisDevice(t *testing.T) {
	self, peer := member("self"), member("peer")
	org := Org{Self: self, Members: []Member{peer}}
	for name, test := range map[string]struct {
		as     Member
		barred bool
	}{"this device": {self, true}, "its name, other keys": {member("self"), true}, "a member": {peer, false}, "unknown": {member("new"), false}} {
		if org.bars(test.as.Device, test.as.MasterPublic, test.as.ServerPublic) != test.barred {
			t.Errorf("%s: want barred %v", name, test.barred)
		}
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

func TestSubmissionAskedBeforeTheManagingDevicesChangeIsNotWritten(t *testing.T) {
	self, peer := member("self"), member("peer")
	for name, test := range map[string]struct {
		after   []string
		written bool
	}{
		"one more":  {[]string{"other", "peer", "self"}, false},
		"one less":  {[]string{"self"}, false},
		"unchanged": {[]string{"other", "self"}, true},
	} {
		x := open(t)
		begin(t, x, sign(self, signedroster.StateActive, 1, 1))
		row := sign(peer, signedroster.StateActive, 1, 1)
		p := PutParams{Signer: public(), Rows: []Row{row}}
		host := &pinned{org: Org{ID: "root", Self: self, Manager: self, Managers: []string{"other", "self"}}, before: func(int) {}}
		x.host = host
		if err := x.apply("root", nil, func(l *list) error { l.source = "self"; return nil }); err != nil {
			t.Fatal(err)
		}
		host.before = func(int) {
			if err := x.Reassign("root", []string{"other", "self"}, test.after); err != nil {
				t.Fatal(err)
			}
		}
		if err := x.submitted(t, p); (err == nil) != test.written || err != nil && err != errOrg {
			t.Errorf("%s: %v", name, err)
		}
		if l, _ := x.store.get("root"); l.signer != public() || (len(l.rows.Rows()) == 2) != test.written {
			t.Errorf("%s: %d rows", name, len(l.rows.Rows()))
		}
		host.before = func(int) {}
		if err := x.submitted(t, p); err != nil {
			t.Errorf("%s: control: the next submission counts: %v", name, err)
		}
	}
}
