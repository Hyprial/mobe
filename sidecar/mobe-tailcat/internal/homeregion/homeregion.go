// Package homeregion keeps a restarted sidecar on the relay region its peers
// already know.
//
// Organization members and invitations store the authority's full Tailcat
// address, relay included, and nothing refreshes that copy. Picking the
// fastest region again on every start therefore moved an authority out of its
// members' reach. The previous region comes from, in order: the organizations
// this device is the authority of, then the address file the last start wrote.
// Both already exist in 0.5.6.2 homes, so the first start after an upgrade
// keeps the region too.
//
// An address carries no usable region ID (tailcat zeroes it when encoding), so
// regions are matched by relay host and port.
//
// Speed never moves a device. It moves only when the previous region refuses
// ConnectAttempts real relay connections and a latency measurement got an
// answer from another region. Both run at once because the daemon allows ten
// seconds for the whole start: a dead region costs no more than the measurement
// every start used to wait for, and a live one no longer waits for it.
package homeregion

import (
	"cmp"
	"context"
	"encoding/json"
	"net"
	"os"
	"slices"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/tailscale/tailcat"
	"tailscale.com/derp/derphttp"
	"tailscale.com/net/netmon"
	"tailscale.com/net/netns"
	"tailscale.com/tailcfg"
	"tailscale.com/types/key"
	"tailscale.com/types/logger"
)

const (
	ConnectAttempts = 2
	ConnectTimeout  = 2 * time.Second
)

// Reasons are complete log messages; they never carry an address.
const (
	ReasonKept     = "relay region kept: same as before"
	ReasonKeptDown = "relay region kept: it does not answer, and no other region does either"
	ReasonMoved    = "relay region changed: the previous one does not answer"
	ReasonRetired  = "relay region changed: the previous one is no longer in the relay list"
)

type storedOrgs struct {
	Tailnets map[string]struct {
		Authority struct {
			ServerPublic string `json:"serverPublic"`
			Address      string `json:"address"`
		} `json:"authority"`
		Members map[string]struct {
			State string `json:"state"`
		} `json:"members"`
		Closed bool `json:"closed"`
	} `json:"tailnets"`
}

func endpoint(node *tailcfg.DERPNode) string {
	return net.JoinHostPort(node.HostName, strconv.Itoa(cmp.Or(node.DERPPort, 443)))
}

func relays(address string) []string {
	info, err := tailcat.ParseAddr(tailcat.Addr(strings.TrimSpace(address)))
	if err != nil {
		return nil
	}
	var found []string
	for _, region := range info.Region {
		for _, node := range region.Nodes {
			if node.HostName != "" {
				found = append(found, endpoint(node))
			}
		}
	}
	return found
}

func overlap(a, b []string) bool {
	return slices.ContainsFunc(a, func(relay string) bool { return slices.Contains(b, relay) })
}

// Previous returns the relays ("host:port") of the region this device should stay on,
// or nil on a first start. When organizations recorded different regions, the
// last used one wins if it is among them, otherwise the one with the most
// active members. An unreadable file counts as absent: membership.Open reports
// a damaged store itself.
func Previous(storePath, addressFile, serverPublic string) []string {
	var last []string
	if data, err := os.ReadFile(addressFile); err == nil {
		last = relays(string(data))
	}
	var store storedOrgs
	if data, err := os.ReadFile(storePath); err != nil || json.Unmarshal(data, &store) != nil {
		return last
	}
	ids := make([]string, 0, len(store.Tailnets))
	for id := range store.Tailnets {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	var best []string
	most := -1
	for _, id := range ids {
		org := store.Tailnets[id]
		if org.Closed || org.Authority.ServerPublic != serverPublic {
			continue
		}
		known := relays(org.Authority.Address)
		if len(known) == 0 {
			continue
		}
		if overlap(known, last) {
			return last
		}
		active := 0
		for _, member := range org.Members {
			if member.State == "active" {
				active++
			}
		}
		if active > most {
			best, most = known, active
		}
	}
	if best == nil {
		return last
	}
	return best
}

// Chooser holds the two network probes so tests can observe them.
type Chooser struct {
	Connect func(context.Context, *tailcfg.DERPRegion) error
	Fastest func(context.Context, *tailcfg.DERPMap) (tailcfg.DERPRegionID, error)
}

// Default probes the real network.
var Default = Chooser{Connect: connect, Fastest: tailcat.PickBestRegion}

// Choose returns the region to listen on and why. A nil region means the
// previous one left the list and the caller should select as on a first start.
func (c Chooser) Choose(ctx context.Context, dm *tailcfg.DERPMap, previous []string) (*tailcfg.DERPRegion, string) {
	var home *tailcfg.DERPRegion
	for _, region := range dm.Regions {
		if slices.ContainsFunc(region.Nodes, func(node *tailcfg.DERPNode) bool {
			return slices.Contains(previous, endpoint(node))
		}) {
			home = region
			break
		}
	}
	if home == nil {
		return nil, ReasonRetired
	}
	ctx, stop := context.WithCancel(ctx)
	defer stop()
	fastest := make(chan *tailcfg.DERPRegion, 1)
	go func() {
		id, err := c.Fastest(ctx, dm)
		if err != nil {
			id = 0
		}
		fastest <- dm.Regions[id]
	}()
	for range ConnectAttempts {
		attempt, cancel := context.WithTimeout(ctx, ConnectTimeout)
		err := c.Connect(attempt, home)
		cancel()
		if err == nil {
			return home, ReasonKept
		}
	}
	if other := <-fastest; other != nil && other != home {
		return other, ReasonMoved
	}
	return home, ReasonKeptDown
}

// connect uses a throwaway key: the device's own key would displace a live
// connection of the same identity.
func connect(ctx context.Context, region *tailcfg.DERPRegion) error {
	netns.SetEnabled(false)
	client := derphttp.NewRegionClient(key.NewNode(), logger.Discard, netmon.NewStatic(), func() *tailcfg.DERPRegion { return region })
	defer client.Close()
	return client.Connect(ctx)
}
