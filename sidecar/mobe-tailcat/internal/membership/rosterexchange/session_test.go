// The checks that have to be made in the same step as the change itself. No order of
// frames reaches the moment between the two, so these tests hand an update a session
// that stopped fitting. The rest is tested through real stores in rostertest.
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

func TestLimitsHoldTheLargestListBothWays(t *testing.T) {
	row, _ := json.Marshal([]any{Row{make([]byte, signedroster.MaxRow), make([]byte, 64)}, strings.Repeat("d", signedroster.MaxText), strings.Repeat("a", 2048)})
	pages := (1024 + pageLimit/len(row) - 1) / (pageLimit / len(row))
	if 2*(1024*len(row)+pages*(frameLimit-pageLimit)) > mostBytes || 4*pages+4 > mostFrames {
		t.Errorf("%d bytes a row, %d pages: the limits are too small", len(row), pages)
	}
	near, far := net.Pipe()
	defer near.Close()
	defer far.Close()
	l := newLink(near, "q")
	l.bytes = mostBytes
	if l.tell(challengeEvent, challenge{make([]byte, 32)}) == nil {
		t.Error("sent more than one connection may carry")
	}
	go func() { _, _ = far.Write([]byte("{}\n")) }()
	if l.read(&struct{}{}) == nil {
		t.Error("read more than one connection may carry")
	}
}
