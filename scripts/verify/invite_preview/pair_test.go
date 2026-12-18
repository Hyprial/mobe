package decisiontest

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net"
	"os"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"tailscale.com/types/key"
)

func TestPrivatePair(t *testing.T) {
	in, out := json.NewDecoder(os.Stdin), json.NewEncoder(os.Stdout)
	var root string
	if in.Decode(&root) != nil || root == "" {
		t.Fatal("root")
	}
	server, master := key.NewNode(), key.NewNode()
	path, self := seedAuthorityKeys(t, root, server, master)
	f := &peerFixture{path: path, authority: self, server: server, derive: deriveFor(master)}
	f.setClient(t, "bob")
	a, err := membership.Open(path, self, f.derive, nil)
	if err != nil {
		t.Fatal("open")
	}
	defer a.Close()
	a.SetRedemptionKeys(key.NodePrivate{}, server)
	client := f.client(t, func(context.Context, membership.Authority) (net.Conn, error) {
		l, r := net.Pipe()
		go a.ServeControl(r, f.peer)
		return l, nil
	})
	out.Encode([]membership.Sender{self, f.sender})
	for {
		var c struct {
			Side   string
			Op     string
			Params json.RawMessage
		}
		if in.Decode(&c) != nil {
			return
		}
		if c.Op == "snapshot" {
			data, err := os.ReadFile(path)
			if err != nil {
				t.Fatal("state")
			}
			d := sha256.Sum256(data)
			out.Encode(map[string]any{"digest": hex.EncodeToString(d[:])})
			continue
		}
		m := a
		if c.Side == "client" {
			m = client
		}
		request := membership.Request{V: membership.ProtocolVersion, RequestID: "pair", Op: c.Op, Params: c.Params}
		req, err := membership.Parse(mustJSONBytes(t, request), false)
		var result json.RawMessage
		if err == nil {
			result, err = m.Execute(t.Context(), req)
		}
		if err != nil {
			out.Encode(map[string]string{"failure": membership.Code(err)})
			continue
		}
		out.Encode(result)
	}
}
