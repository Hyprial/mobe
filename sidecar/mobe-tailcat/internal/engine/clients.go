// During Down, the detached client pool owns transport shutdown. Lease
// release still invalidates leases under the engine lock.
//
// A direct message names what both devices know. With the revision of the pair, from the
// signed list, both rows must be active now and this device must admit the peer. With any
// other revision it is the member list of the managing device, checked as before.
package engine

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"net"
	"net/url"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/tailscale/tailcat"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/controllog"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/outbound"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/signedroster"
	"go4.org/mem"
	"tailscale.com/types/key"
)

type pooledClient struct {
	network      *outbound.Diagnostics
	poolKey      string
	address      string
	client       *outbound.Client
	refs         int
	leases       map[*clientLease]struct{}
	ready        atomic.Bool
	closeOnce    sync.Once
	closeErr     error
	closeForTest func()
}

type clientLease struct {
	entry *pooledClient
}

var errClientUnavailable = errors.New("tailcat client unavailable")

func parseClientAddress(address string) (tailcat.ConnInfo, error) {
	info, err := tailcat.ParseAddr(tailcat.Addr(address))
	if err != nil {
		return tailcat.ConnInfo{}, fmt.Errorf("%w: address is not a valid tailcat address", ErrBadInput)
	}
	return info, nil
}

// acquireClientLocked shares one lazily-started Tailcat transport between all
// mesh and service listeners for one server public key. Address or PSK changes
// cannot create a second connection with the same derived identity while the
// existing generation still has leases. The caller holds e.mu.
func (e *Engine) acquireClientLocked(address string) (*clientLease, error) {
	info, err := parseClientAddress(address)
	if err != nil {
		return nil, err
	}
	poolKey := info.ServerPublic.String()
	entry := e.clients[poolKey]
	if entry == nil || entry.address != address {
		clientKey, err := keys.DeriveClientPrivate(e.material.ClientPrivate, info.ServerPublic.NodePublic)
		if err != nil {
			return nil, err
		}
		network := &outbound.Diagnostics{}
		client := e.regionHints.NewClient(clientKey, tailcat.Addr(address), info, network)
		replacement := &pooledClient{
			poolKey: poolKey, address: address, client: client, network: network,
			leases: make(map[*clientLease]struct{}),
		}
		if entry != nil {
			// Close the old DERP connection before publishing a replacement
			// with the same derived key, then migrate every surviving lease.
			if err := entry.close(); err != nil {
				return nil, fmt.Errorf("%w: previous client generation did not close", errClientUnavailable)
			}
			replacement.refs = entry.refs
			for lease := range entry.leases {
				lease.entry = replacement
				replacement.leases[lease] = struct{}{}
			}
			entry.refs = 0
			entry.leases = nil
		}
		entry = replacement
		e.clients[poolKey] = entry
	}
	lease := &clientLease{entry: entry}
	entry.refs++
	entry.leases[lease] = struct{}{}
	return lease, nil
}

// dialTCPPort keeps the server's client generation after a failed stream
// dial. A port-level failure does not prove that the shared transport is bad,
// and replacing it while mesh or service leases remain would put two DERP
// connections with the same per-server identity on the relay.
func (e *Engine) dialTCPPort(ctx context.Context, lease *clientLease, port uint16) (net.Conn, error) {
	e.mu.Lock()
	if lease == nil || lease.entry == nil {
		e.mu.Unlock()
		return nil, errClientUnavailable
	}
	entry := lease.entry
	client := entry.client
	e.mu.Unlock()
	if client == nil {
		return nil, errClientUnavailable
	}
	// Tailcat's DialTCPPort registers only once per client. A restarted
	// server loses that registration, while this pooled client stays alive.
	// Resend it on the SAME transport; never replace a shared generation
	// merely because a port dial failed. Ping's cached ack is not a fresh
	// health check: the TCP operation must still establish connectivity.
	if _, err := client.Ping(ctx); err != nil {
		return nil, err
	}
	remote, err := client.DialTCPPort(ctx, port)
	if err != nil {
		return nil, err
	}
	entry.ready.Store(true)
	return remote, nil
}

// releaseClientLocked drops one listener lease. The transport closes only
// after the final mesh/service lease is gone. The caller holds e.mu.
func (e *Engine) releaseClientLocked(lease *clientLease) {
	if lease == nil || lease.entry == nil {
		return
	}
	entry := lease.entry
	lease.entry = nil
	delete(entry.leases, lease)
	if entry.refs > 0 {
		entry.refs--
	}
	if entry.refs > 0 {
		return
	}
	if e.clients[entry.poolKey] == entry {
		delete(e.clients, entry.poolKey)
		drainCtx, cancel := context.WithTimeout(context.Background(), tcpDrainTimeout)
		entry.drainTCP(drainCtx)
		cancel()
		_ = entry.close()
	}
}

func (entry *pooledClient) close() error {
	entry.closeOnce.Do(func() {
		if entry.closeForTest != nil {
			entry.closeForTest()
			return
		}
		if entry.client != nil {
			entry.closeErr = entry.client.Close()
		}
	})
	return entry.closeErr
}

func (entry *pooledClient) drainTCP(ctx context.Context) {
	if entry.client != nil && entry.ready.Load() {
		_ = entry.client.DrainTCP(ctx)
	}
}

func (e *Engine) clientLeaseCount(address string) int {
	e.mu.Lock()
	defer e.mu.Unlock()
	poolKey := address
	if info, err := parseClientAddress(address); err == nil {
		poolKey = info.ServerPublic.String()
	}
	if client := e.clients[poolKey]; client != nil {
		return client.refs
	}
	return 0
}

// diskDERPMapCache persists Tailcat DERP map responses owner-only so a
// temporary map fetch failure falls back to the last good bytes.
type diskDERPMapCache struct{ dir string }

func (c diskDERPMapCache) paths(rawURL string) (string, string) {
	base := filepath.Join(c.dir, "derpmap-"+url.QueryEscape(rawURL))
	return base + ".json", base + ".etag"
}

func (c diskDERPMapCache) Get(rawURL string) ([]byte, string, time.Time, bool) {
	dataPath, etagPath := c.paths(rawURL)
	info, err := os.Stat(dataPath)
	if err != nil {
		return nil, "", time.Time{}, false
	}
	data, err := os.ReadFile(dataPath)
	if err != nil {
		return nil, "", time.Time{}, false
	}
	etag, _ := os.ReadFile(etagPath)
	return data, strings.TrimSpace(string(etag)), info.ModTime(), true
}

func (c diskDERPMapCache) Put(rawURL string, data []byte, etag string) error {
	if err := os.MkdirAll(c.dir, 0o700); err != nil {
		return err
	}
	if err := os.Chmod(c.dir, 0o700); err != nil {
		return err
	}
	dataPath, etagPath := c.paths(rawURL)
	if err := os.WriteFile(dataPath, data, 0o600); err != nil {
		return err
	}
	if err := os.Chmod(dataPath, 0o600); err != nil {
		return err
	}
	if err := os.WriteFile(etagPath, []byte(etag), 0o600); err != nil {
		return err
	}
	return os.Chmod(etagPath, 0o600)
}

func (e *Engine) startMembership(cfg UpConfig) error {
	self := membership.Sender{Owner: cfg.Owner, DeviceID: cfg.DeviceID, MasterPublic: e.material.ClientPublic().String(), ServerPublic: e.material.ServerPublic().String(), Address: string(e.server.TailcatAddr())}
	master := e.material.ClientPrivate
	derive := func(server string) (string, error) {
		pub, err := key.ParseNodePublicUntyped(mem.S(strings.TrimPrefix(server, "nodekey:")))
		if err != nil {
			return "", ErrBadInput
		}
		d, err := keys.DeriveClientPrivate(master, pub)
		if err != nil {
			return "", err
		}
		return d.Public().String(), nil
	}
	member, err := membership.Open(cfg.MembershipStore, self, derive, e.dialControl, cfg.SignedRoster)
	if err != nil {
		return err
	}
	member.SetLog(e.Logf)
	if e.controlLog == nil {
		e.controlLog = controllog.New(e.Logf)
	}
	member.SetControlLog(e.controlLog)
	if err := member.SigningKeyFileError(); err != nil && e.Logf != nil {
		e.Logf("%v; every device submits its key again", err)
	}
	e.mu.Lock()
	e.membership = member
	e.controlPairs = map[net.Conn]struct{}{}
	e.mu.Unlock()
	member.SetAdmissionDescriptionProvider(e.AdmissionDescription)
	member.SetRedemptionKeys(e.material.ClientPrivate, e.material.ServerPrivate)
	if member.SignedRosterDamaged() && e.Logf != nil {
		e.Logf("signed device list file cannot be used now; its organizations admit nobody until it can be used again")
	}
	member.SetDisconnect(e.closePeers)
	member.SetHooks(func(id string, rev uint64, code string) { e.membershipChanged(id, rev, code) }, func() bool {
		e.mu.Lock()
		defer e.mu.Unlock()
		return len(e.mapped) == 0 && len(e.services) == 0 && len(e.inboundPairs) == 0 && len(e.exposed) == 0 && len(e.mobileExposed) == 0
	})
	port := cfg.ControlPort
	if port == 0 {
		port = 7448
	}
	ctx, cancel := context.WithTimeout(e.ctx, 30*time.Second)
	defer cancel()
	listener, err := e.server.Listen(ctx, "tcp", ":"+strconv.Itoa(port))
	if err != nil {
		return err
	}
	e.mu.Lock()
	e.control = listener
	e.controlPort = port
	e.wg.Add(2)
	e.mu.Unlock()
	go func() { defer e.wg.Done(); member.Run(e.ctx) }()
	go func() {
		defer e.wg.Done()
		for {
			conn, err := listener.Accept()
			if err != nil {
				return
			}
			pub, ok := e.inboundPeerKey(conn)
			if !ok {
				conn.Close()
				continue
			}
			e.mu.Lock()
			if !e.up || len(e.controlPairs) >= 64 {
				e.mu.Unlock()
				conn.Close()
				continue
			}
			e.controlPairs[conn] = struct{}{}
			e.wg.Add(1)
			e.mu.Unlock()
			go func() {
				defer e.wg.Done()
				member.ServeControl(conn, pub.String())
				e.mu.Lock()
				delete(e.controlPairs, conn)
				e.mu.Unlock()
			}()
		}
	}()
	return nil
}

type controlConn struct {
	net.Conn
	once    sync.Once
	release func()
}

func (c *controlConn) Close() error { err := c.Conn.Close(); c.once.Do(c.release); return err }
func (e *Engine) dialControl(ctx context.Context, a membership.Authority) (net.Conn, error) {
	e.mu.Lock()
	if !e.up {
		e.mu.Unlock()
		return nil, ErrNotUp
	}
	lease, err := e.acquireClientLocked(a.Address)
	if err != nil {
		e.mu.Unlock()
		detail := outbound.ControlFailure(err)
		return nil, &membership.Error{Value: "AUTHORITY_UNREACHABLE", Detail: &detail}
	}
	network := lease.entry.network
	e.mu.Unlock()
	observation := network.Begin()
	defer observation.Close()
	release := func() { e.mu.Lock(); e.releaseClientLocked(lease); e.mu.Unlock() }
	conn, err := e.dialTCPPort(ctx, lease, uint16(a.ControlPort))
	if err != nil {
		detail := observation.Failure(err)
		observation.Close()
		release()
		if info, parseErr := parseClientAddress(a.Address); parseErr == nil {
			detail.ProbeMissing(ctx, info.Region)
		}
		return nil, &membership.Error{Value: "AUTHORITY_UNREACHABLE", Detail: &detail}
	}
	return &controlConn{Conn: conn, release: release}, nil
}
func (e *Engine) Membership(ctx context.Context, r membership.Request) (json.RawMessage, error) {
	e.mu.Lock()
	m := e.membership
	e.mu.Unlock()
	if m == nil {
		return nil, ErrNotUp
	}
	return m.Execute(ctx, r)
}

func checkDMMembership(ctx context.Context, m *membership.Manager, self string, c keys.DMContext) error {
	params, err := json.Marshal(membership.FetchParams{TailnetID: c.TailnetID})
	if err != nil {
		return ErrBadInput
	}
	data, err := m.Execute(ctx, membership.Request{
		V: membership.ProtocolVersion, Op: "membership-status", RequestID: "dm-check", Params: params,
	})
	if err != nil {
		return err
	}
	var status membership.Status
	if json.Unmarshal(data, &status) != nil || len(status.Tailnets) != 1 {
		return ErrBadInput
	}
	tn := status.Tailnets[0]
	if tn.TailnetID != c.TailnetID || tn.Closed || slices.Contains(tn.Removed, c.PeerDeviceID) {
		return ErrBadInput
	}
	revision, number, listed := m.Roster().Pair(c.TailnetID, c.SpaceID,
		signedroster.Peer{Device: self, MasterPublic: c.SelfMasterPublic, ServerPublic: c.SelfServerPublic},
		signedroster.Peer{Device: c.PeerDeviceID, MasterPublic: c.PeerMasterPublic, ServerPublic: c.PeerServerPublic})
	if listed && revision == c.Revision && number == c.TailnetRevision {
		if !tn.MemberReady && !slices.Contains(tn.Listed, c.PeerDeviceID) {
			return ErrBadInput
		}
	} else if !tn.MemberReady || tn.Code != nil || tn.Revision != c.TailnetRevision {
		return ErrBadInput
	}
	var local, peer bool
	for _, row := range tn.Members {
		if row.State != "active" {
			continue
		}
		switch row.DeviceID {
		case self:
			local = row.MasterPublic == c.SelfMasterPublic && row.ServerPublic == c.SelfServerPublic
		case c.PeerDeviceID:
			peer = row.MasterPublic == c.PeerMasterPublic && row.ServerPublic == c.PeerServerPublic
		}
	}
	if !local || !peer {
		return ErrBadInput
	}
	return nil
}

func (e *Engine) DirectMessage(ctx context.Context, op string, c keys.DMContext, msg keys.DMMessage, box keys.DMBox) (json.RawMessage, error) {
	e.mu.Lock()
	if !e.up || e.membership == nil {
		e.mu.Unlock()
		return nil, ErrNotUp
	}
	m, self, material := e.membership, e.deviceID, e.material
	e.mu.Unlock()
	if !c.Valid() || self == c.PeerDeviceID {
		return nil, ErrBadInput
	}
	if err := checkDMMembership(ctx, m, self, c); err != nil {
		return nil, err
	}
	var result any
	switch op {
	case "dm-seal":
		ct, err := material.SealDM(self, c, msg)
		if err != nil {
			return nil, ErrBadInput
		}
		result = keys.DMBox{Ciphertext: ct}
	case "dm-open":
		opened, err := material.OpenDM(self, c, box.Ciphertext)
		if err != nil {
			return nil, ErrBadInput
		}
		result = opened
	default:
		return nil, ErrBadInput
	}
	if err := checkDMMembership(ctx, m, self, c); err != nil {
		return nil, err
	}
	return json.Marshal(result)
}

func (e *Engine) OrgRead(ctx context.Context, cmd membership.OrgRead) (json.RawMessage, error) {
	e.mu.Lock()
	if !e.up || e.membership == nil {
		e.mu.Unlock()
		return nil, ErrNotUp
	}
	m, self, material := e.membership, e.deviceID, e.material
	e.mu.Unlock()
	if cmd.Purpose == "" {
		evidence, err := m.RosterEvidence(cmd.Scope, "")
		if err != nil {
			return nil, err
		}
		return json.Marshal(evidence)
	}
	h := cmd.Header
	local, peer := h.FromDeviceID, h.ToDeviceID
	apply, field := material.SealRoster, "box"
	if cmd.Opening {
		local, peer = peer, local
		apply, field = material.OpenRoster, "plaintext"
	}
	if local != self || !h.Valid(cmd.Purpose, time.Now().UnixMilli()) {
		return nil, ErrBadInput
	}
	authority := h.ToDeviceID
	if cmd.Purpose == "reply" {
		authority = h.FromDeviceID
	}
	scope := membership.AdmissionFetchParams{TailnetID: h.TailnetID, SpaceID: h.SpaceID}
	value, err := m.WithRosterPeer(scope, peer, authority, func(master, server string) (string, error) {
		return apply(self, master, server, h, cmd.Purpose, cmd.Value)
	})
	if err != nil {
		return nil, err
	}
	if ctx.Err() != nil || !h.Valid(cmd.Purpose, time.Now().UnixMilli()) {
		return nil, ErrBadInput
	}
	return json.Marshal(map[string]string{field: value})
}

func (e *Engine) Readiness() membership.Readiness {
	e.mu.Lock()
	m := e.membership
	up := e.up
	e.mu.Unlock()
	if m == nil || !up {
		return membership.Readiness{}
	}
	return m.Readiness()
}
func (e *Engine) permitsSyncAddressLocked(address string) bool {
	return e.permitsAddressLocked(address) || e.membership.AllowsSync("", address)
}
func (e *Engine) permitsAddressLocked(address string) bool {
	return e.membership == nil || e.membership.AllowsAddress(address)
}
func (e *Engine) closePeers(public []string) {
	e.mu.Lock()
	defer e.mu.Unlock()
	pairs := slices.Collect(maps.Keys(e.inboundPairs))
	for _, exposed := range e.exposed {
		pairs = slices.AppendSeq(pairs, maps.Keys(exposed.pairs))
	}
	for _, pair := range pairs {
		if slices.Contains(public, pair.peerKey.String()) {
			pair.close()
			e.disconnected.Add(1)
		}
	}
}

func (e *Engine) membershipChanged(id string, rev uint64, code string) {
	e.mu.Lock()
	m := e.membership
	if !e.up || m == nil {
		e.mu.Unlock()
		return
	}
	for pair := range e.inboundPairs {
		if !m.Admits(pair.peerKey.String()) && !m.AllowsSync(pair.peerKey.String(), "") {
			pair.close()
			e.disconnected.Add(1)
		}
	}
	for _, exposed := range e.exposed {
		for pair := range exposed.pairs {
			if !e.admitsExposureLocked(exposed.gate, pair.peerKey, !pair.peerKey.IsZero()) {
				e.disconnected.Add(1)
				pair.close()
			}
		}
	}
	for name, mapped := range e.mapped {
		if !e.permitsSyncAddressLocked(mapped.address) {
			e.unmapLocked(name, mapped)
		}
	}
	for name, service := range e.services {
		if !m.AllowsAddress(service.request.Address) {
			e.unmapServiceLocked(name, service)
		}
	}
	hook := e.MembershipChanged
	e.mu.Unlock()
	if hook != nil {
		hook(id, rev, code)
	}
}
