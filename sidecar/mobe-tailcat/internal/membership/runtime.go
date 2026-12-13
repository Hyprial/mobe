// Control frames require a newline. Deadline/EOF fragments are transport failures;
// diagnostics retain only the received byte count, never the partial payload.
package membership

import (
	"bufio"
	"bytes"
	"context"
	"crypto/subtle"
	"encoding/base64"
	"encoding/json"
	"io"
	"net"
	"sync"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/outbound"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/redeemproof"
	"tailscale.com/types/key"
)

func response(r Request, data json.RawMessage, err error) Response {
	out := Response{V: r.V, Event: "membership-result", RequestID: r.RequestID, Op: r.Op, Data: data}
	if err != nil {
		out.Event = "error"
		out.Data = nil
		out.Code = Code(err)
		out.Message = "Membership operation failed."
	}
	return out
}

func readControlFrame(reader io.Reader) ([]byte, int, error) {
	scanner := bufio.NewScanner(reader)
	scanner.Buffer(make([]byte, 4096), MaxFrame+1)
	received := 0
	scanner.Split(func(data []byte, atEOF bool) (int, []byte, error) {
		received = len(data)
		if index := bytes.IndexByte(data, '\n'); index >= 0 {
			return index + 1, data[:index], nil
		}
		if atEOF {
			return 0, nil, io.ErrUnexpectedEOF
		}
		return 0, nil, nil
	})
	if scanner.Scan() {
		return scanner.Bytes(), len(scanner.Bytes()), nil
	}
	if err := scanner.Err(); err != nil {
		return nil, received, err
	}
	return nil, received, io.EOF
}

// ServeControl handles exactly one bounded frame. The engine owns the listener
// and resolves peer from the actual Tailcat transport, never request JSON.
func (m *Manager) ServeControl(conn net.Conn, peer string) {
	defer conn.Close()
	deadline := time.Now().Add(Timeout)
	_ = conn.SetDeadline(deadline)
	frame, _, err := readControlFrame(conn)
	if err != nil {
		return
	}
	r, err := Parse(frame, true)
	if err == nil && r.Op == admissionFetchOp {
		ctx, cancel := context.WithDeadline(context.Background(), deadline)
		defer cancel()
		data, err := m.serveAdmissionDescription(ctx, r, peer)
		_ = json.NewEncoder(conn).Encode(response(r, data, err))
		return
	}
	if err == nil && r.Op == "invite-redeem" {
		ctx, cancel := context.WithDeadline(context.Background(), deadline)
		defer cancel()
		data, err := m.serveInviteRedeem(ctx, r, peer)
		m.mu.Lock()
		hook := m.changed
		id, _ := paramsIdentity(r)
		rev := uint64(0)
		if tn := m.store.Tailnets[id]; tn != nil {
			rev = tn.Revision
		}
		m.mu.Unlock()
		if hook != nil && (err == nil || Code(err) == "MEMBERSHIP_STORE_INVALID") {
			code := ""
			if err != nil {
				code = Code(err)
			}
			hook(id, rev, code)
		}
		r.V = 1
		_ = json.NewEncoder(conn).Encode(response(r, data, err))
		return
	}
	var data json.RawMessage
	if err == nil {
		m.mu.Lock()
		if m.closed {
			err = fail("MEMBERSHIP_STORE_INVALID")
		} else {
			data, err = m.localLocked(r, *r.Sender, peer, true)
		}
		hook := m.changed
		id, _ := paramsIdentity(r)
		rev := uint64(0)
		if tn := m.store.Tailnets[id]; tn != nil {
			rev = tn.Revision
		}
		m.mu.Unlock()
		if hook != nil && ((err == nil && r.Op != "roster-fetch") || Code(err) == "MEMBERSHIP_STORE_INVALID") {
			code := ""
			if err != nil {
				code = Code(err)
			}
			hook(id, rev, code)
		}
	}
	r.V = 1
	_ = json.NewEncoder(conn).Encode(response(r, data, err))
}

func (m *Manager) fetchAdmissionDescription(ctx context.Context, pin Authority, r Request, self Sender) (json.RawMessage, error) {
	var params AdmissionFetchParams
	_ = json.Unmarshal(r.Params, &params)
	data, err := m.exchange(ctx, pin, r, self)
	if err != nil {
		return nil, err
	}
	var result AdmissionFetchResult
	_ = json.Unmarshal(data, &result)
	if result.TailnetID != params.TailnetID || result.SpaceID != params.SpaceID || result.AuthorityDeviceID != pin.DeviceID {
		return nil, fail("AUTHORITY_PIN_MISMATCH")
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	tn := m.store.Tailnets[params.TailnetID]
	if tn == nil || tn.Authority != pin {
		return nil, fail("AUTHORITY_PIN_MISMATCH")
	}
	if tn.Closed || !m.valid(tn, time.Now()) {
		return nil, fail("MEMBER_REVOKED")
	}
	return data, nil
}

func (m *Manager) serveAdmissionDescription(ctx context.Context, r Request, peer string) (json.RawMessage, error) {
	var params AdmissionFetchParams
	_ = json.Unmarshal(r.Params, &params)
	m.mu.Lock()
	_, err := m.localLocked(r, *r.Sender, peer, true)
	if err != nil {
		m.mu.Unlock()
		return nil, err
	}
	pin := m.store.Tailnets[params.TailnetID].Authority
	provider := m.admissionDescription
	m.mu.Unlock()
	if provider == nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	description, err := provider(ctx, params, *r.Sender)
	if err != nil {
		return nil, err
	}
	if ctx.Err() != nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if _, err := m.localLocked(r, *r.Sender, peer, true); err != nil {
		return nil, err
	}
	if m.store.Tailnets[params.TailnetID].Authority != pin {
		return nil, fail("AUTHORITY_PIN_MISMATCH")
	}
	result, err := bounded(AdmissionFetchResult{params.TailnetID, params.SpaceID, pin.DeviceID, description})
	if err == nil {
		err = ValidateResult(admissionFetchOp, result)
	}
	return result, err
}

func (m *Manager) ExchangeRedemption(ctx context.Context, pin Authority, r Request) (json.RawMessage, error) {
	var p RedeemParams
	if r.Op != "invite-redeem" || decodeParams(r.Params, &p) != nil || !validInviteV3(p.Invite) {
		return nil, fail("BAD_REQUEST")
	}
	if p.Invite.Authority != pin {
		return nil, fail("AUTHORITY_PIN_MISMATCH")
	}
	m.mu.Lock()
	self := m.self
	m.mu.Unlock()
	return m.exchangeVersion(ctx, pin, r, self, PeerVersion)
}

func (m *DecisionStore) ServeRedemption(conn net.Conn, peer string, server key.NodePrivate, derive Derive) {
	defer conn.Close()
	deadline := time.Now().Add(Timeout)
	if conn.SetDeadline(deadline) != nil {
		return
	}
	frame, _, err := readControlFrame(conn)
	if err != nil {
		return
	}
	r, err := parseVersion(frame, true, PeerVersion)
	var data json.RawMessage
	if err == nil {
		if r.Op != "invite-redeem" {
			err = fail("BAD_REQUEST")
		} else {
			data, err = m.redeem(conn, r, peer, server, derive, deadline)
		}
	}
	r.V = PeerVersion
	_ = json.NewEncoder(conn).Encode(response(r, data, err))
}

func (m *Manager) exchange(ctx context.Context, pin Authority, r Request, self Sender) (json.RawMessage, error) {
	return m.exchangeVersion(ctx, pin, r, self, 1)
}

func (m *Manager) exchangeVersion(ctx context.Context, pin Authority, r Request, self Sender, version int) (json.RawMessage, error) {
	if m.dial == nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	ctx, cancel := context.WithTimeout(ctx, Timeout)
	defer cancel()
	conn, err := m.dial(ctx, pin)
	if err != nil {
		if Code(err) == "AUTHORITY_UNREACHABLE" {
			return nil, err
		}
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	defer conn.Close()
	deadline, _ := ctx.Deadline()
	_ = conn.SetDeadline(deadline)
	done := context.AfterFunc(ctx, func() { conn.Close() })
	defer done()
	r.V = version
	r.Sender = &self
	if err := json.NewEncoder(conn).Encode(r); err != nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	result, err := readReply(ctx, conn, r)
	if err != nil {
		return nil, err
	}
	if version == PeerVersion && r.Op == "invite-redeem" && result.Event != "error" {
		if result.Event != "invite-challenge" || result.Code != "" {
			return nil, fail("BAD_REQUEST")
		}
		if err := m.answerChallenge(conn, r, pin, self, result.Data); err != nil {
			return nil, err
		}
		result, err = readReply(ctx, conn, r)
		if err != nil {
			return nil, err
		}
	}
	if result.Event == "error" {
		if result.Code == "" {
			return nil, fail("BAD_REQUEST")
		}
		return nil, fail(result.Code)
	}
	if result.Event != "membership-result" || result.Data == nil || ValidateResult(r.Op, result.Data) != nil {
		return nil, fail("BAD_REQUEST")
	}
	if version == PeerVersion && r.Op == "invite-redeem" {
		var p RedeemParams
		if result.Code != "" || json.Unmarshal(r.Params, &p) != nil || !validRedemptionRoster(result.Data, p, self) {
			return nil, fail("BAD_REQUEST")
		}
	}
	if time.Now().After(deadline) {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	return result.Data, nil
}
func (m *Manager) noteFailure(id, code string) {
	m.mu.Lock()
	m.codes[id] = code
	// A definitive revocation or invalid snapshot cannot keep stale admission.
	if code == "MEMBERSHIP_STORE_INVALID" || code == "MEMBER_REVOKED" || code == "MEMBER_UNKNOWN" || code == "ROSTER_ROLLBACK" || code == "AUTHORITY_PIN_MISMATCH" {
		delete(m.leases, id)
	}
	hook := m.changed
	rev := uint64(0)
	if tn := m.store.Tailnets[id]; tn != nil {
		rev = tn.Revision
	}
	m.mu.Unlock()
	if hook != nil {
		hook(id, rev, code)
	}
}

// Run refreshes without a daemon maintenance tick. Expiry checks are separate
// from network calls so an unreachable authority cannot delay stream closure.
func (m *Manager) Run(ctx context.Context) {
	ticker := time.NewTicker(time.Second)
	defer ticker.Stop()
	refresh := time.NewTicker(60 * time.Second)
	defer refresh.Stop()
	workerDone := make(chan struct{}, 1)
	running := false
	start := func() {
		if running {
			return
		}
		running = true
		go func() { m.Refresh(ctx); workerDone <- struct{}{} }()
	}
	start()
	for {
		select {
		case <-ctx.Done():
			if running {
				<-workerDone
			}
			return
		case <-workerDone:
			running = false
		case <-refresh.C:
			start()
		case <-ticker.C:
			m.Expire()
		}
	}
}
func (m *Manager) Expire() {
	m.mu.Lock()
	if m.closed {
		m.mu.Unlock()
		return
	}
	changes := map[string]uint64{}
	for id, end := range m.leases {
		if !time.Now().Before(end) {
			delete(m.leases, id)
			m.codes[id] = "MEMBERSHIP_LEASE_EXPIRED"
			if tn := m.store.Tailnets[id]; tn != nil {
				changes[id] = tn.Revision
			}
		}
	}
	hook := m.changed
	m.mu.Unlock()
	if hook != nil {
		for id, rev := range changes {
			hook(id, rev, "MEMBERSHIP_LEASE_EXPIRED")
		}
	}
}
func (m *Manager) Refresh(ctx context.Context) {
	m.refreshMu.Lock()
	defer m.refreshMu.Unlock()
	m.mu.Lock()
	ids := []string{}
	for id := range m.store.Tailnets {
		if !m.suspended[id] {
			ids = append(ids, id)
		}
	}
	m.mu.Unlock()
	var workers sync.WaitGroup
	defer workers.Wait()
	for _, id := range ids {
		if ctx.Err() != nil {
			return
		}
		workers.Add(1)
		go func() { defer workers.Done(); m.refreshTailnet(ctx, id) }()
	}
}
func (m *Manager) refreshTailnet(ctx context.Context, id string) {
	_, err := m.Execute(ctx, Request{V: ProtocolVersion, Op: "roster-fetch", RequestID: randomToken(), Params: marshal(FetchParams{id})})
	if err != nil {
		return
	}
	m.mu.Lock()
	tn := m.store.Tailnets[id]
	need := false
	if tn != nil && m.valid(tn, time.Now()) {
		row := tn.Members[m.self.DeviceID]
		need = row.Address != m.self.Address
		for _, member := range tn.Members {
			if member.State == "active" && row.ClientPublicByServer[member.ServerPublic] == "" {
				need = true
			}
		}
	}
	addr := m.self.Address
	m.mu.Unlock()
	if need {
		_, _ = m.Execute(ctx, Request{V: ProtocolVersion, Op: "member-announce", RequestID: randomToken(), Params: marshal(AnnounceParams{randomToken(), id, addr, map[string]string{}})})
	}
}

func readReply(ctx context.Context, conn net.Conn, r Request) (Response, error) {
	frame, received, readErr := readControlFrame(conn)
	if readErr != nil {
		if ctx.Err() != nil {
			readErr = ctx.Err()
		}
		detail := outbound.ControlFailure(readErr)
		detail.BytesReceived = &received
		return Response{}, &Error{Value: "AUTHORITY_UNREACHABLE", Detail: &detail}
	}
	var result Response
	if Decode(frame, &result) != nil {
		return Response{}, fail("BAD_REQUEST")
	}
	if result.V != r.V {
		return Response{}, fail("PEER_UPGRADE_REQUIRED")
	}
	if result.RequestID != r.RequestID || result.Op != r.Op {
		return Response{}, fail("BAD_REQUEST")
	}
	return result, nil
}

func checkInviteAdmitPreconditions[I any](store membershipStore[I], tn *storedTailnet[I], invite Invite, s Sender, peer, selfServer string, keys map[string]string, hasDerive bool) error {
	if invite.SpaceID == tn.TailnetID {
		if tn.Authority.Owner == s.Owner {
			return fail("MEMBER_CONFLICT")
		}
		if _, exists := tn.Members[s.DeviceID]; exists {
			return fail("MEMBER_CONFLICT")
		}
		for _, row := range tn.Members {
			if row.Owner == s.Owner {
				return fail("MEMBER_CONFLICT")
			}
		}
		incomingKeys := map[string]struct{}{
			s.MasterPublic: {},
			s.ServerPublic: {},
		}
		for _, derived := range keys {
			incomingKeys[derived] = struct{}{}
		}
		for _, otherTn := range store.Tailnets {
			for dev, row := range otherTn.Members {
				if row.State != "active" {
					continue
				}
				if dev == s.DeviceID {
					if row.Owner != s.Owner || row.MasterPublic != s.MasterPublic || row.ServerPublic != s.ServerPublic {
						return fail("MEMBER_CONFLICT")
					}
					continue
				}
				if _, hit := incomingKeys[row.MasterPublic]; hit {
					return fail("MEMBER_CONFLICT")
				}
				if _, hit := incomingKeys[row.ServerPublic]; hit {
					return fail("MEMBER_CONFLICT")
				}
				for _, derived := range row.ClientPublicByServer {
					if _, hit := incomingKeys[derived]; hit {
						return fail("MEMBER_CONFLICT")
					}
				}
			}
		}
		if !hasDerive {
			return fail("BAD_REQUEST")
		}
		return nil
	}
	row, ok := tn.Members[s.DeviceID]
	if !ok {
		if tn.Authority.Owner == s.Owner {
			return fail("MEMBER_CONFLICT")
		}
		for _, member := range tn.Members {
			if member.Owner == s.Owner {
				return fail("MEMBER_CONFLICT")
			}
		}
		return fail("MEMBER_UNKNOWN")
	}
	if !sameIdentity(row, s) {
		return fail("MEMBER_CONFLICT")
	}
	if row.State != "active" {
		return fail("MEMBER_REVOKED")
	}
	if peer == "" || row.ClientPublicByServer[selfServer] != peer {
		return fail("MEMBER_CONFLICT")
	}
	return nil
}

func sameInviteClaim(invite Invite, s Sender) bool {
	return invite.Owner == s.Owner &&
		invite.DeviceID == s.DeviceID &&
		invite.MasterPublic == s.MasterPublic &&
		invite.ServerPublic == s.ServerPublic
}

type redemptionKeys struct{ master, server key.NodePrivate }

func (m *Manager) SetRedemptionKeys(master, server key.NodePrivate) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.proofKeys = redemptionKeys{master, server}
}

const (
	deviceProof = "device"
	masterProof = "master"
)

func proofKey(invite Invite) string {
	if invite.BoundClientPublic != "" {
		return deviceProof
	}
	return masterProof
}

type challengeData struct {
	ProofKey   string `json:"proofKey"`
	SpaceID    string `json:"spaceId"`
	Generation string `json:"generation"`
	Nonce      string `json:"nonce"`
}

type proofFrame struct {
	V         int    `json:"v"`
	Op        string `json:"op"`
	RequestID string `json:"requestId"`
	MAC       string `json:"mac"`
}

func decodeProofBytes(s string) ([32]byte, bool) {
	var value [32]byte
	if len(s) != base64.RawURLEncoding.EncodedLen(len(value)) {
		return value, false
	}
	n, err := base64.RawURLEncoding.Strict().Decode(value[:], []byte(s))
	return value, err == nil && n == len(value)
}

func proofContext(p RedeemParams, peer, master, scope, generation string, nonce [32]byte) redeemproof.Context {
	return redeemproof.Context{
		Peer: peer, AuthorityID: p.Invite.Authority.DeviceID,
		AuthorityServer: p.Invite.Authority.ServerPublic, TailnetID: p.Invite.TailnetID,
		SpaceID: scope, InviteID: p.Invite.InviteID, Generation: generation,
		MasterPublic: master, OperationID: p.OperationID, Challenge: nonce,
	}
}

func (m *Manager) answerChallenge(conn net.Conn, r Request, pin Authority, self Sender, data json.RawMessage) error {
	var challenge challengeData
	var p RedeemParams
	if DecodeFields(data, &challenge) != nil || !ID(challenge.SpaceID, 1024) || !ID(challenge.Generation, 128) || json.Unmarshal(r.Params, &p) != nil || p.Invite.Authority != pin {
		return fail("BAD_REQUEST")
	}
	nonce, ok := decodeProofBytes(challenge.Nonce)
	if !ok {
		return fail("BAD_REQUEST")
	}
	m.mu.Lock()
	master := m.proofKeys.master
	m.mu.Unlock()
	if master.IsZero() {
		return fail("INVITE_INVALID")
	}
	c := proofContext(p, p.ClientPublicByServer[pin.ServerPublic], self.MasterPublic, challenge.SpaceID, challenge.Generation, nonce)
	var mac [32]byte
	var err error
	switch challenge.ProofKey {
	case deviceProof:
		var server key.NodePublic
		if server.UnmarshalText([]byte(pin.ServerPublic)) != nil || server.String() != pin.ServerPublic {
			return fail("BAD_REQUEST")
		}
		derived, deriveErr := keys.DeriveClientPrivate(master, server)
		if deriveErr != nil {
			return fail("INVITE_INVALID")
		}
		c.MasterPublic = ""
		mac, err = redeemproof.ProveDevice(derived, c)
	case masterProof:
		mac, err = redeemproof.Prove(master, c)
	default:
		return fail("BAD_REQUEST")
	}
	if err != nil {
		return fail("INVITE_INVALID")
	}
	if json.NewEncoder(conn).Encode(proofFrame{PeerVersion, "invite-proof", r.RequestID, base64.RawURLEncoding.EncodeToString(mac[:])}) != nil {
		return fail("AUTHORITY_UNREACHABLE")
	}
	return nil
}

var zeroWriteReleaseCodes = map[string]string{
	"NO_WRITE_MEMBER_CONFLICT":           "MEMBER_CONFLICT",
	"NO_WRITE_ORG_ACTION_NOT_AUTHORIZED": "ORG_ACTION_NOT_AUTHORIZED",
	"NO_WRITE_INVITE_INVALID":            "INVITE_INVALID",
	"NO_WRITE_AUTHORITY_REQUIRED":        "AUTHORITY_REQUIRED",
}

func (m *Manager) releaseClaimedInvite(id, inviteID string, pin Authority, peer string, s Sender) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.closed || m.poisoned {
		return fail("MEMBERSHIP_STORE_INVALID")
	}
	tn := m.store.Tailnets[id]
	if tn == nil || tn.Authority != pin || !isAuthority(tn.Authority, m.self) || tn.Closed {
		return nil
	}
	cur, ok := tn.Invites[inviteID]
	if !ok || cur.State != "claimed" || cur.Peer != peer || !sameInviteClaim(cur, s) {
		return nil
	}
	next := cloneStore(m.store)
	released := next.Tailnets[id].Invites[inviteID]
	released.State = "issued"
	released.Owner = ""
	released.DeviceID = ""
	released.Peer = ""
	released.MasterPublic = ""
	released.ServerPublic = ""
	next.Tailnets[id].Invites[inviteID] = released
	return m.commit(next)
}

func (m *Manager) serveInviteRedeem(ctx context.Context, r Request, peer string) (json.RawMessage, error) {
	var p RedeemParams
	_ = json.Unmarshal(r.Params, &p)
	s := *r.Sender
	id, operation := paramsIdentity(r)
	normal := normalized(r, s)
	claimKey := id + "\x00" + p.Invite.InviteID

	var (
		pin        Authority
		spaceID    string
		inviteID   string
		admit      MemberAdmitProvider
		claimDone  chan struct{}
		freshClaim bool
	)

	for {
		m.mu.Lock()
		if m.closed || m.poisoned {
			m.mu.Unlock()
			return nil, fail("MEMBERSHIP_STORE_INVALID")
		}
		tn := m.store.Tailnets[id]
		if tn == nil {
			m.mu.Unlock()
			return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
		}
		if !isAuthority(tn.Authority, m.self) {
			m.mu.Unlock()
			return nil, fail("AUTHORITY_REQUIRED")
		}
		if tn.Closed {
			m.mu.Unlock()
			return nil, fail("MEMBER_REVOKED")
		}
		if p.Invite.Version != 3 {
			m.mu.Unlock()
			return nil, fail("INVITE_VERSION_UNSUPPORTED")
		}
		invite, ok := tn.Invites[p.Invite.InviteID]
		if !ok ||
			invite.SpaceID == "" ||
			p.Invite.Authority != tn.Authority ||
			subtle.ConstantTimeCompare([]byte(p.Invite.Token), []byte(invite.Token)) != 1 ||
			p.Invite.ExpiresAtMs != invite.ExpiresAtMs ||
			invite.State == "revoked" {
			m.mu.Unlock()
			return nil, fail("INVITE_INVALID")
		}
		if !validSender(s) || !address(s.Address, s.ServerPublic, false) || !validPeerBinding(p.ClientPublicByServer, m.self.ServerPublic, peer, s) {
			m.mu.Unlock()
			return nil, fail("MEMBER_CONFLICT")
		}
		if invite.BoundClientPublic != "" || invite.BoundOwner != "" || invite.BoundSubject != "" {
			if invite.BoundClientPublic == "" || invite.BoundOwner == "" || invite.BoundSubject == "" || peer == "" || peer != invite.BoundClientPublic || s.Owner != invite.BoundOwner {
				m.mu.Unlock()
				return nil, fail("INVITE_INVALID")
			}
		}

		switch invite.State {
		case "redeemed":
			if invite.Peer != peer {
				m.mu.Unlock()
				return nil, fail("INVITE_CONSUMED")
			}
			if !sameInviteClaim(invite, s) {
				m.mu.Unlock()
				return nil, fail("MEMBER_CONFLICT")
			}
			row, ok := tn.Members[s.DeviceID]
			if !ok {
				m.mu.Unlock()
				return nil, fail("MEMBER_UNKNOWN")
			}
			if row.State != "active" {
				m.mu.Unlock()
				return nil, fail("MEMBER_REVOKED")
			}
			if !sameIdentity(row, s) || row.ClientPublicByServer[m.self.ServerPublic] != peer {
				m.mu.Unlock()
				return nil, fail("MEMBER_CONFLICT")
			}
			if operation != "" {
				if receipt, ok := m.store.Operations[operation]; ok {
					m.mu.Unlock()
					if string(receipt.Request) != string(normal) {
						return nil, fail("OPERATION_CONFLICT")
					}
					return receipt.Result, nil
				}
			}
			rr := roster(tn)
			rr.DeviceID = s.DeviceID
			result := rr
			for _, receipt := range m.store.Operations {
				if receipt.Op != "invite-redeem" || receipt.TailnetID != id {
					continue
				}
				var prior struct {
					Params RedeemParams `json:"params"`
					Sender Sender       `json:"sender"`
				}
				if json.Unmarshal(receipt.Request, &prior) == nil &&
					prior.Params.Invite.InviteID == invite.InviteID &&
					prior.Sender.DeviceID == s.DeviceID {
					var original Roster
					if json.Unmarshal(receipt.Result, &original) == nil {
						result = original
						break
					}
				}
			}
			data, err := bounded(result)
			if err != nil {
				m.mu.Unlock()
				return nil, err
			}
			if operation != "" {
				next := cloneStore(m.store)
				next.Operations[operation] = Receipt{operation, r.Op, id, normal, data}
				if err := m.commit(next); err != nil {
					m.mu.Unlock()
					return nil, err
				}
			}
			m.mu.Unlock()
			return data, nil

		case "claimed":
			if invite.Peer != peer {
				m.mu.Unlock()
				return nil, fail("INVITE_CONSUMED")
			}
			if !sameInviteClaim(invite, s) {
				m.mu.Unlock()
				return nil, fail("MEMBER_CONFLICT")
			}
			if waitCh, busy := m.claiming[claimKey]; busy {
				m.mu.Unlock()
				select {
				case <-waitCh:
					continue
				case <-ctx.Done():
					return nil, fail("AUTHORITY_UNREACHABLE")
				}
			}
			if operation != "" {
				if receipt, ok := m.store.Operations[operation]; ok {
					m.mu.Unlock()
					if string(receipt.Request) != string(normal) {
						return nil, fail("OPERATION_CONFLICT")
					}
					return receipt.Result, nil
				}
			}
			if err := checkInviteAdmitPreconditions(m.store, tn, invite, s, peer, m.self.ServerPublic, p.ClientPublicByServer, m.derive != nil); err != nil {
				m.mu.Unlock()
				return nil, err
			}
			claimDone = make(chan struct{})
			m.claiming[claimKey] = claimDone
			pin = tn.Authority
			spaceID = invite.SpaceID
			inviteID = invite.InviteID
			admit = m.memberAdmit
			freshClaim = false
			m.mu.Unlock()

		case "issued":
			if operation != "" {
				if _, ok := m.store.Operations[operation]; ok {
					m.mu.Unlock()
					return nil, fail("OPERATION_CONFLICT")
				}
			}
			if time.Now().UnixMilli() >= invite.ExpiresAtMs {
				m.mu.Unlock()
				return nil, fail("INVITE_EXPIRED")
			}
			if err := checkInviteAdmitPreconditions(m.store, tn, invite, s, peer, m.self.ServerPublic, p.ClientPublicByServer, m.derive != nil); err != nil {
				m.mu.Unlock()
				return nil, err
			}
			next := cloneStore(m.store)
			claimed := next.Tailnets[id].Invites[invite.InviteID]
			claimed.State = "claimed"
			claimed.Owner = s.Owner
			claimed.DeviceID = s.DeviceID
			claimed.Peer = peer
			claimed.MasterPublic = s.MasterPublic
			claimed.ServerPublic = s.ServerPublic
			next.Tailnets[id].Invites[invite.InviteID] = claimed
			if err := m.commit(next); err != nil {
				m.mu.Unlock()
				return nil, err
			}
			claimDone = make(chan struct{})
			m.claiming[claimKey] = claimDone
			pin = tn.Authority
			spaceID = invite.SpaceID
			inviteID = invite.InviteID
			admit = m.memberAdmit
			freshClaim = true
			m.mu.Unlock()

		default:
			m.mu.Unlock()
			return nil, fail("INVITE_INVALID")
		}
		break
	}

	defer func() {
		m.mu.Lock()
		delete(m.claiming, claimKey)
		close(claimDone)
		m.mu.Unlock()
	}()

	if admit == nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	if err := admit(ctx, MemberAdmitParams{
		TailnetID: id,
		SpaceID:   spaceID,
		InviteID:  inviteID,
		Owner:     s.Owner,
		DeviceID:  s.DeviceID,
		Peer:      peer,
	}); err != nil {
		if mapped, ok := zeroWriteReleaseCodes[Code(err)]; ok {
			if freshClaim && ctx.Err() == nil {
				if relErr := m.releaseClaimedInvite(id, inviteID, pin, peer, s); relErr != nil {
					return nil, relErr
				}
			}
			return nil, fail(mapped)
		}
		return nil, err
	}
	if ctx.Err() != nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}

	m.mu.Lock()
	defer m.mu.Unlock()
	if m.closed || m.poisoned {
		return nil, fail("MEMBERSHIP_STORE_INVALID")
	}
	tn := m.store.Tailnets[id]
	if tn == nil {
		return nil, fail("MEMBERSHIP_NOT_INITIALIZED")
	}
	if tn.Authority != pin || !isAuthority(tn.Authority, m.self) {
		return nil, fail("AUTHORITY_PIN_MISMATCH")
	}
	if tn.Closed {
		return nil, fail("MEMBER_REVOKED")
	}
	invite, ok := tn.Invites[inviteID]
	if !ok ||
		invite.SpaceID == "" ||
		subtle.ConstantTimeCompare([]byte(p.Invite.Token), []byte(invite.Token)) != 1 ||
		invite.ExpiresAtMs != p.Invite.ExpiresAtMs ||
		invite.State == "revoked" {
		return nil, fail("INVITE_INVALID")
	}
	if invite.State != "claimed" || invite.Peer != peer || !sameInviteClaim(invite, s) {
		return nil, fail("MEMBER_CONFLICT")
	}
	if operation != "" {
		if receipt, ok := m.store.Operations[operation]; ok {
			if string(receipt.Request) != string(normal) {
				return nil, fail("OPERATION_CONFLICT")
			}
			return receipt.Result, nil
		}
	}
	if err := checkInviteAdmitPreconditions(m.store, tn, invite, s, peer, m.self.ServerPublic, p.ClientPublicByServer, m.derive != nil); err != nil {
		return nil, err
	}

	next := cloneStore(m.store)
	current := next.Tailnets[id]
	if invite.SpaceID == current.TailnetID {
		if err := current.addRootMember(m.self.DeviceID, s, p.ClientPublicByServer, m.derive); err != nil {
			return nil, err
		}
	} else {
		local := current.Members[m.self.DeviceID]
		if local.ClientPublicByServer[s.ServerPublic] == "" && m.derive != nil {
			derived, err := m.derive(s.ServerPublic)
			if err != nil {
				return nil, err
			}
			current.Revision++
			local.ClientPublicByServer[s.ServerPublic] = derived
			local.Revision = current.Revision
			current.Members[m.self.DeviceID] = local
		}
	}
	inv := current.Invites[inviteID]
	inv.State = "redeemed"
	current.Invites[inviteID] = inv

	rr := roster(current)
	rr.DeviceID = s.DeviceID
	data, err := bounded(rr)
	if err != nil {
		return nil, err
	}
	if _, err := bounded(roster(current)); err != nil {
		return nil, err
	}
	if operation != "" {
		next.Operations[operation] = Receipt{operation, r.Op, id, normal, data}
	}
	if err := m.commit(next); err != nil {
		return nil, err
	}
	return data, nil
}
