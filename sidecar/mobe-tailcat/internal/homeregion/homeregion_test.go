// In the engine restart test the old relay answers no latency probe, so an engine
// that measures again always lands on the other one.

package homeregion_test

import (
	"context"
	"crypto/sha256"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"

	"github.com/tailscale/tailcat"
	"tailscale.com/tailcfg"
	"tailscale.com/types/key"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/engine"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/homeregion"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/labrelay"
)

func region(id tailcfg.DERPRegionID, host string) *tailcfg.DERPRegion {
	return &tailcfg.DERPRegion{RegionID: id, RegionCode: host, Nodes: []*tailcfg.DERPNode{{Name: host, RegionID: id, HostName: host}}}
}

func relayMap(regions ...*tailcfg.DERPRegion) *tailcfg.DERPMap {
	dm := &tailcfg.DERPMap{Regions: map[tailcfg.DERPRegionID]*tailcfg.DERPRegion{}}
	for _, r := range regions {
		dm.Regions[r.RegionID] = r
	}
	return dm
}

func address(server key.NodePublic, r *tailcfg.DERPRegion) string {
	info := tailcat.ConnInfo{ServerPublic: tailcat.NodePublic{NodePublic: server}, Region: []*tailcfg.DERPRegion{r}}
	return string(info.Addr())
}

type org struct {
	authority key.NodePublic
	region    *tailcfg.DERPRegion
	active    int
	closed    bool
}

func home(t *testing.T, last string, orgs map[string]org) (string, string) {
	t.Helper()
	dir := t.TempDir()
	store, addressFile := filepath.Join(dir, "membership.json"), filepath.Join(dir, "address")
	tailnets := map[string]any{}
	for id, o := range orgs {
		members := map[string]any{"gone": map[string]any{"state": "tombstone"}}
		for i := range o.active {
			members[string(rune('a'+i))] = map[string]any{"state": "active"}
		}
		tailnets[id] = map[string]any{"closed": o.closed, "members": members,
			"authority": map[string]any{"serverPublic": o.authority.String(), "address": address(o.authority, o.region)}}
	}
	data, err := json.Marshal(map[string]any{"schemaVersion": 1, "tailnets": tailnets})
	if err != nil {
		t.Fatal(err)
	}
	for path, content := range map[string][]byte{store: data, addressFile: []byte(last + "\n")} {
		if err := os.WriteFile(path, content, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return store, addressFile
}

func TestPreviousPrefersWhatMembersRecorded(t *testing.T) {
	self, peer := key.NewNode().Public(), key.NewNode().Public()
	a, b, c := region(1, "a.example"), region(2, "b.example"), region(3, "c.example")
	tests := map[string]struct {
		last *tailcfg.DERPRegion
		orgs map[string]org
		want string
	}{
		"authority that already moved returns to the recorded region": {b, map[string]org{"o": {self, a, 2, false}}, "a.example:443"},
		"plain member keeps its last region":                          {b, map[string]org{"o": {peer, a, 2, false}}, "b.example:443"},
		"no organization keeps the last region":                       {b, nil, "b.example:443"},
		"closed organization does not count":                          {b, map[string]org{"o": {self, a, 2, true}}, "b.example:443"},
		"several regions: the last one wins if recorded":              {b, map[string]org{"o1": {self, a, 5, false}, "o2": {self, b, 1, false}}, "b.example:443"},
		"several regions: otherwise the most members win":             {c, map[string]org{"o1": {self, a, 1, false}, "o2": {self, b, 3, false}}, "b.example:443"},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			store, file := home(t, address(self, tt.last), tt.orgs)
			if got := homeregion.Previous(store, file, self.String()); !slices.Equal(got, []string{tt.want}) {
				t.Fatalf("previous = %v, want %s", got, tt.want)
			}
		})
	}
}

func TestPreviousReadsDamagedAndMissingFilesAsAbsent(t *testing.T) {
	self := key.NewNode().Public()
	store, file := home(t, address(self, region(2, "b.example")), nil)
	if err := os.WriteFile(store, []byte("{"), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := homeregion.Previous(store, file, self.String()); !slices.Equal(got, []string{"b.example:443"}) {
		t.Fatalf("damaged store: %v", got)
	}
	if got := homeregion.Previous(filepath.Join(t.TempDir(), "none"), filepath.Join(t.TempDir(), "none"), self.String()); got != nil {
		t.Fatalf("first start: %v", got)
	}
}

func TestChooseMovesOnlyWhenAnotherRegionAnswers(t *testing.T) {
	a, b := region(1, "a.example"), region(2, "b.example")
	down := errors.New("down")
	tests := map[string]struct {
		connect  []error
		fastest  tailcfg.DERPRegionID
		failure  error
		previous string
		want     *tailcfg.DERPRegion
		reason   string
	}{
		"reachable, does not wait for the measurement": {[]error{nil}, 2, nil, "a.example:443", a, homeregion.ReasonKept},
		"one failed try is not enough":                 {[]error{down, nil}, 2, nil, "a.example:443", a, homeregion.ReasonKept},
		"down, another answers":                        {[]error{down, down}, 2, nil, "a.example:443", b, homeregion.ReasonMoved},
		"down, measurement empty":                      {[]error{down, down}, 0, nil, "a.example:443", a, homeregion.ReasonKeptDown},
		"down, measurement failed":                     {[]error{down, down}, 0, down, "a.example:443", a, homeregion.ReasonKeptDown},
		"down, only the old region answers":            {[]error{down, down}, 1, nil, "a.example:443", a, homeregion.ReasonKeptDown},
		"left the list":                                {nil, 2, nil, "gone.example:443", nil, homeregion.ReasonRetired},
		"same host on another port":                    {nil, 2, nil, "a.example:8443", nil, homeregion.ReasonRetired},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			tries := 0
			chooser := homeregion.Chooser{
				Connect: func(context.Context, *tailcfg.DERPRegion) error { tries++; return tt.connect[tries-1] },
				Fastest: func(ctx context.Context, _ *tailcfg.DERPMap) (tailcfg.DERPRegionID, error) {
					if tt.reason == homeregion.ReasonKept {
						<-ctx.Done()
					}
					return tt.fastest, tt.failure
				},
			}
			got, reason := chooser.Choose(t.Context(), relayMap(a, b), []string{tt.previous})
			if got != tt.want || reason != tt.reason || tries != len(tt.connect) {
				t.Fatalf("got %v %q tries=%d", got, reason, tries)
			}
		})
	}
}

func TestDefaultProbesRealRelays(t *testing.T) {
	lab := func(id tailcfg.DERPRegionID, relay *labrelay.Relay) *tailcfg.DERPRegion {
		config, r := relay.Config(), region(id, "127.0.0.1")
		node := r.Nodes[0]
		node.IPv4, node.IPv6, node.STUNTestIP = config.Host, "none", config.Host
		node.DERPPort, node.STUNPort, node.InsecureForTests = config.DERPPort, config.STUNPort, true
		return r
	}
	stopped, err := labrelay.New()
	if err != nil {
		t.Fatal(err)
	}
	old, other := lab(1, stopped), lab(2, labrelay.Start(t))
	self := key.NewNode().Public()
	store, file := home(t, address(self, old), nil)
	previous := homeregion.Previous(store, file, self.String())
	if got, reason := homeregion.Default.Choose(t.Context(), relayMap(old, other), previous); got != old || reason != homeregion.ReasonKept {
		t.Fatalf("live relay: %v %q", got, reason)
	}
	stopped.Close()
	if got, reason := homeregion.Default.Choose(t.Context(), relayMap(old, other), previous); got != other || reason != homeregion.ReasonMoved {
		t.Fatalf("stopped relay: %v %q", got, reason)
	}
}

func TestEngineKeepsItsRelayAcrossARestart(t *testing.T) {
	pinned := func(id tailcfg.DERPRegionID, stun bool) *tailcfg.DERPRegion {
		config, r := labrelay.Start(t).Config(), region(id, "127.0.0.1")
		node := r.Nodes[0]
		conn, err := tls.Dial("tcp", net.JoinHostPort(config.Host, strconv.Itoa(config.DERPPort)), &tls.Config{InsecureSkipVerify: true})
		if err != nil {
			t.Fatal(err)
		}
		defer conn.Close()
		node.CertName = fmt.Sprintf("sha256-raw:%x", sha256.Sum256(conn.ConnectionState().PeerCertificates[0].Raw))
		node.IPv4, node.IPv6, node.STUNTestIP = config.Host, "none", config.Host
		node.DERPPort, node.STUNPort = config.DERPPort, -1
		if stun {
			node.STUNPort = config.STUNPort
		}
		return r
	}
	old, other := pinned(1, false), pinned(2, true)
	var offered atomic.Pointer[tailcfg.DERPMap]
	offered.Store(relayMap(old))
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_ = json.NewEncoder(w).Encode(offered.Load())
	}))
	defer server.Close()
	dir := t.TempDir()
	keyFile, addressFile := filepath.Join(dir, "key"), filepath.Join(dir, "address")
	if _, err := keys.Generate(keyFile, false); err != nil {
		t.Fatal(err)
	}
	start := func() (int, []string) {
		var logged []string
		eng := &engine.Engine{Logf: func(format string, args ...any) { logged = append(logged, fmt.Sprintf(format, args...)) }}
		if _, _, err := eng.Up(t.Context(), engine.UpConfig{KeyFile: keyFile, PeerPort: 7447, AddressFile: addressFile,
			DERPMapURL: server.URL, DERPMapCacheDir: filepath.Join(t.TempDir(), "cache")}); err != nil {
			t.Fatal(err)
		}
		defer eng.Down()
		data, err := os.ReadFile(addressFile)
		if err != nil {
			t.Fatal(err)
		}
		info, err := tailcat.ParseAddr(tailcat.Addr(strings.TrimSpace(string(data))))
		if err != nil {
			t.Fatal(err)
		}
		return info.Region[0].Nodes[0].DERPPort, logged
	}
	if port, _ := start(); port != old.Nodes[0].DERPPort {
		t.Fatalf("first start used port %d", port)
	}
	offered.Store(relayMap(old, other))
	port, logged := start()
	if port != old.Nodes[0].DERPPort || !slices.Contains(logged, homeregion.ReasonKept) {
		t.Fatalf("restart moved to port %d, log %q", port, logged)
	}
}
