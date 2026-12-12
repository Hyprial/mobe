// Synthetic fixtures and store helpers for membership decision tests.
package decisiontest

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/tailscale/tailcat"
	"go4.org/mem"
	"tailscale.com/types/key"
)

type testIdentity struct {
	owner     string
	device    string
	server    key.NodePrivate
	master    key.NodePrivate
	addr      string
	serverPub string
	masterPub string
}

func newIdentity(t *testing.T, owner, device string) testIdentity {
	t.Helper()
	srv := key.NewNode()
	mst := key.NewNode()
	info := tailcat.ConnInfo{
		ServerPublic: tailcat.NodePublic{NodePublic: srv.Public()},
		RegionID:     1,
	}
	return testIdentity{
		owner:     owner,
		device:    device,
		server:    srv,
		master:    mst,
		addr:      string(info.Addr()),
		serverPub: srv.Public().String(),
		masterPub: mst.Public().String(),
	}
}

func (id testIdentity) sender() membership.Sender {
	return membership.Sender{
		Owner:        id.owner,
		DeviceID:     id.device,
		MasterPublic: id.masterPub,
		ServerPublic: id.serverPub,
		Address:      id.addr,
	}
}

func (id testIdentity) authority(port int) membership.Authority {
	return membership.Authority{
		Owner:        id.owner,
		DeviceID:     id.device,
		MasterPublic: id.masterPub,
		ServerPublic: id.serverPub,
		Address:      id.addr,
		ControlPort:  port,
	}
}

func (id testIdentity) derive(serverPub string) (string, error) {
	pub, err := key.ParseNodePublicUntyped(mem.S(strings.TrimPrefix(serverPub, "nodekey:")))
	if err != nil {
		return "", err
	}
	d, err := keys.DeriveClientPrivate(id.master, pub)
	if err != nil {
		return "", err
	}
	return d.Public().String(), nil
}

func mustJSON(t *testing.T, v any) json.RawMessage {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func localReq(t *testing.T, op, reqID string, params any) membership.Request {
	t.Helper()
	return membership.Request{
		V:         membership.ProtocolVersion,
		Op:        op,
		RequestID: reqID,
		Params:    mustJSON(t, params),
	}
}

func openAuthority(t *testing.T, id testIdentity, tailnetID string) (*membership.Manager, string, membership.Authority) {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "auth")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	storePath := filepath.Join(dir, "membership.json")
	m, err := membership.Open(storePath, id.sender(), id.derive, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(m.Close)
	auth := id.authority(7448)
	_, err = m.Execute(context.Background(), localReq(t, "membership-init", "init", membership.InitParams{
		OperationID: "op-init-" + tailnetID,
		TailnetID:   tailnetID,
		Authority:   auth,
		Migration:   membership.Migration{Source: "new", SourceDigest: "", Completed: true},
		Members: []membership.Member{{
			Owner:                id.owner,
			DeviceID:             id.device,
			MasterPublic:         id.masterPub,
			ServerPublic:         id.serverPub,
			ClientPublicByServer: map[string]string{},
			Address:              id.addr,
			State:                "active",
			Revision:             1,
		}},
	}))
	if err != nil {
		t.Fatal(err)
	}
	return m, storePath, auth
}

func openMember(t *testing.T, member testIdentity, auth membership.Authority, tailnetID string) *membership.Manager {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "member")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	storePath := filepath.Join(dir, "membership.json")
	m, err := membership.Open(storePath, member.sender(), member.derive, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(m.Close)
	_, err = m.Execute(context.Background(), localReq(t, "membership-init", "init-m", membership.InitParams{
		OperationID: "op-init-m-" + tailnetID,
		TailnetID:   tailnetID,
		Authority:   auth,
		Migration:   membership.Migration{Source: "new", SourceDigest: "", Completed: true},
		Members:     []membership.Member{},
	}))
	if err != nil {
		t.Fatal(err)
	}
	return m
}

func readStore(t *testing.T, path string) membership.Store {
	t.Helper()
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var s membership.Store
	if err := json.Unmarshal(data, &s); err != nil {
		t.Fatal(err)
	}
	return s
}

func writeStoreFile(t *testing.T, path string, value any) {
	t.Helper()
	b := mustJSON(t, value)
	if err := os.WriteFile(path, b, 0600); err != nil {
		t.Fatal(err)
	}
}
