package addressbook

import (
	"context"
	"errors"
	"net"
	"os"
	"path/filepath"
	"slices"
	"sync"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/rosterexchange"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/strictjson"
	"github.com/tailscale/tailcat"
	"tailscale.com/types/key"
)

type relayMoveHost struct {
	org     rosterexchange.Org
	peers   []Peer
	lookups []string
	dial    func(context.Context, rosterexchange.Org, rosterexchange.Member) (net.Conn, error)
}

func (h *relayMoveHost) Org(id string) (rosterexchange.Org, bool) {
	h.lookups = append(h.lookups, id)
	return h.org, id == h.org.ID
}

func (h *relayMoveHost) Peers() []Peer { return h.peers }
func (h *relayMoveHost) Moved(string)  {}

func (h *relayMoveHost) Dial(ctx context.Context, org rosterexchange.Org, peer rosterexchange.Member) (net.Conn, error) {
	return h.dial(ctx, org, peer)
}

func TestANoticeUsesTheNextReadyOrganization(t *testing.T) {
	t.Setenv(Switch, "1")
	const paused, ready = "paused", "ready"
	oldAddr := func(server key.NodePrivate) tailcat.ConnInfo {
		return tailcat.ConnInfo{ServerPublic: tailcat.NodePublic{NodePublic: server.Public()}, RegionID: 1}
	}
	names := func(address, server string) bool {
		info, err := tailcat.ParseAddr(tailcat.Addr(address))
		return err == nil && info.ServerPublic.String() == server
	}
	senderMaster, senderServer := key.NewNode(), key.NewNode()
	receiverMaster, receiverServer := key.NewNode(), key.NewNode()
	previous := oldAddr(senderServer)
	current := previous
	current.RegionID = 2
	oldSender := rosterexchange.Member{Device: "sender", MasterPublic: senderMaster.Public().String(), ServerPublic: senderServer.Public().String(), Address: string(previous.Addr())}
	newSender := oldSender
	newSender.Address = string(current.Addr())
	receiverAddr := oldAddr(receiverServer)
	receiverMember := rosterexchange.Member{Device: "receiver", MasterPublic: receiverMaster.Public().String(), ServerPublic: receiverServer.Public().String(), Address: string(receiverAddr.Addr())}

	receiverHost := &relayMoveHost{
		org:   rosterexchange.Org{ID: ready, Self: receiverMember, Master: receiverMaster, Server: receiverServer, Members: []rosterexchange.Member{oldSender}},
		peers: []Peer{{Org: ready, Member: oldSender, Ready: true}},
		dial: func(_ context.Context, org rosterexchange.Org, peer rosterexchange.Member) (net.Conn, error) {
			if org.ID != ready || peer != newSender {
				return nil, errors.New("unexpected callback target")
			}
			near, far := net.Pipe()
			_ = far.Close()
			return near, nil
		},
	}
	dir := filepath.Join(t.TempDir(), "private")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	senderPath, receiverPath := filepath.Join(dir, "sender.addresses"), filepath.Join(dir, "receiver.addresses")
	receiver := Open(receiverPath, receiverHost, receiverMember.Address, names)
	connection, err := keys.DeriveClientPrivate(senderMaster, receiverServer.Public())
	if err != nil {
		t.Fatal(err)
	}
	var serving sync.WaitGroup
	senderHost := &relayMoveHost{
		org:   rosterexchange.Org{ID: ready, Self: newSender, Master: senderMaster, Server: senderServer, Members: []rosterexchange.Member{receiverMember}},
		peers: []Peer{{Org: paused, Member: receiverMember, Ready: true}, {Org: ready, Member: receiverMember, Ready: true}},
		dial: func(_ context.Context, org rosterexchange.Org, peer rosterexchange.Member) (net.Conn, error) {
			if org.ID != ready || peer != receiverMember {
				return nil, errors.New("unexpected notice target")
			}
			near, far := net.Pipe()
			deadline := time.Now().Add(limit)
			_ = far.SetDeadline(deadline)
			serving.Go(func() {
				defer far.Close()
				if frame, _, err := strictjson.Frame(far, frameLimit); err == nil {
					receiver.Serve(far, frame, connection.Public().String(), deadline)
				}
			})
			return near, nil
		},
	}
	if before := Open(senderPath, senderHost, oldSender.Address, names); before == nil || !before.stored {
		t.Fatal("could not store the sender's previous address")
	}
	sender := Open(senderPath, senderHost, newSender.Address, names)
	if sender == nil || !sender.stored || !slices.Equal(sender.saved.Pending, []string{receiverMember.ServerPublic}) {
		t.Fatal("the sender did not store one pending notice for the receiver")
	}
	if receiver == nil || !receiver.stored {
		t.Fatal("could not store the receiver's address book")
	}

	var tasks []func()
	sender.Step(t.Context(), func(task func()) { tasks = append(tasks, task) })
	if len(tasks) != 1 {
		t.Fatalf("first step scheduled %d notice tasks, want 1", len(tasks))
	}
	tasks[0]()
	serving.Wait()

	storedReceiver, exists, err := load(receiverPath)
	if err != nil || !exists || storedReceiver.SchemaVersion != 1 {
		t.Fatalf("could not read the receiver's address book: %v", err)
	}
	if learned := storedReceiver.Learned[newSender.ServerPublic]; learned != sender.saved.Own {
		t.Fatalf("first step did not save the sender's new address on the receiver (organizations checked: %v)", senderHost.lookups)
	}
	if !slices.Equal(senderHost.lookups, []string{paused, ready}) {
		t.Fatalf("organizations checked: %v, want [%s %s]", senderHost.lookups, paused, ready)
	}
	storedSender, exists, err := load(senderPath)
	if err != nil || !exists || storedSender.SchemaVersion != 1 || len(storedSender.Pending) != 0 {
		t.Fatalf("the acknowledged notice is still pending or the sender's address book is unreadable: %v", err)
	}
}
