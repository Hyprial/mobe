// Control frames require a newline. Deadline/EOF fragments are transport failures;
// diagnostics retain only the received byte count, never the partial payload.
// The engine resolves the authenticated peer for the membership control stream.
package membership

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net"
	"sync"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/outbound"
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

type controlReader struct {
	scanner  *bufio.Scanner
	received int
}

func newControlReader(reader io.Reader) *controlReader {
	r := &controlReader{scanner: bufio.NewScanner(reader)}
	r.scanner.Buffer(make([]byte, 4096), MaxFrame+1)
	r.scanner.Split(func(data []byte, atEOF bool) (int, []byte, error) {
		r.received = len(data)
		if index := bytes.IndexByte(data, '\n'); index >= 0 {
			return index + 1, data[:index], nil
		}
		if atEOF {
			return 0, nil, io.ErrUnexpectedEOF
		}
		return 0, nil, nil
	})
	return r
}

func (r *controlReader) read() ([]byte, int, error) {
	r.received = 0
	if r.scanner.Scan() {
		return r.scanner.Bytes(), len(r.scanner.Bytes()), nil
	}
	if err := r.scanner.Err(); err != nil {
		return nil, r.received, err
	}
	return nil, r.received, io.EOF
}

func (m *Manager) ServeControl(conn net.Conn, peer string) string {
	defer conn.Close()
	deadline := time.Now().Add(Timeout)
	_ = conn.SetDeadline(deadline)
	reader := newControlReader(conn)
	frame, _, err := reader.read()
	if err != nil {
		return ""
	}
	r, err := Parse(frame, true)
	if err != nil {
		var identify inviteIdentify
		if decodeParams(frame, &identify) == nil && identify.V == 1 && identify.Op == "invite-redeem" &&
			identify.Phase == "identify" && ID(identify.RequestID, 128) && ID(identify.Params.TailnetID, 1024) {
			ctx, cancel := context.WithDeadline(context.Background(), deadline)
			defer cancel()
			m.serveUIDInvite(ctx, reader, conn, identify, peer)
			return ""
		}
	}
	if err == nil && r.Op == admissionFetchOp {
		ctx, cancel := context.WithDeadline(context.Background(), deadline)
		defer cancel()
		data, err := m.serveAdmissionDescription(ctx, r, peer)
		_ = json.NewEncoder(conn).Encode(response(r, data, err))
		return ""
	}
	var data json.RawMessage
	if err == nil {
		m.mu.Lock()
		if m.closed {
			err = fail("MEMBERSHIP_STORE_INVALID")
		} else {
			data, err = m.localLocked(r, *r.Sender, peer, true)
		}
		if r.Op == "org-leave-notice" {
			m.mu.Unlock()
			if err != nil {
				return ""
			}
			var notice LeaveNoticeParams
			_ = json.Unmarshal(r.Params, &notice)
			return notice.SpaceID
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
	return ""
}

func (m *Manager) serveUIDInvite(ctx context.Context, reader *controlReader, conn net.Conn, identify inviteIdentify, peer string) {
	r := Request{V: 1, Op: identify.Op, RequestID: identify.RequestID}
	enc := json.NewEncoder(conn)
	m.mu.Lock()
	tn, err := m.uidInviteAuthorityLocked(identify.Params.TailnetID)
	var pin Authority
	if err == nil {
		pin = tn.Authority
	}
	device := m.self.DeviceID
	m.mu.Unlock()
	if err != nil {
		_ = enc.Encode(response(r, nil, err))
		return
	}
	if err := enc.Encode(Response{V: 1, Op: r.Op, RequestID: r.RequestID, Event: "invite-redeem-peer",
		Data: marshal(invitePeer{TailnetID: identify.Params.TailnetID, AuthorityDeviceID: device})}); err != nil {
		return
	}
	frame, _, err := reader.read()
	if err != nil {
		return
	}
	proof, err := parseRequest(frame, true, true)
	id, _ := paramsIdentity(proof)
	if err == nil && (proof.Op != r.Op || proof.RequestID != r.RequestID || id != identify.Params.TailnetID) {
		err = fail("BAD_REQUEST")
	}
	var data json.RawMessage
	if err == nil {
		data, err = m.redeemUIDInvite(ctx, pin, proof, peer)
	}
	_ = enc.Encode(response(r, data, err))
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

func (m *Manager) sendLeaveNotice(ctx context.Context, pin Authority, r Request, self Sender) (json.RawMessage, error) {
	if m.dial == nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	conn, err := m.dial(ctx, pin)
	if err != nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	defer conn.Close()
	deadline, _ := ctx.Deadline()
	if conn.SetWriteDeadline(deadline) != nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	stop := context.AfterFunc(ctx, func() { conn.Close() })
	defer stop()
	r.V, r.Sender = 1, &self
	if json.NewEncoder(conn).Encode(r) != nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	return json.RawMessage(`{}`), nil
}

func (m *Manager) exchange(ctx context.Context, pin Authority, r Request, self Sender) (json.RawMessage, error) {
	if m.dial == nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	var redeem RedeemParams
	if r.Op == "invite-redeem" {
		_ = json.Unmarshal(r.Params, &redeem)
	}
	if redeem.Invite.OrgBinding != nil && (!validAuthority(pin) || pin != redeem.Invite.Authority ||
		redeem.Invite.AuthorityKeyFingerprint != serverKeyFingerprint(pin.ServerPublic)) {
		return nil, fail("AUTHORITY_PIN_MISMATCH")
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
	r.V = 1
	r.Sender = &self
	reader := newControlReader(conn)
	encoder := json.NewEncoder(conn)
	if redeem.Invite.OrgBinding != nil {
		if err := identifyInvitePeer(ctx, encoder, reader, r, redeem.Invite); err != nil {
			return nil, err
		}
	}
	if err := encoder.Encode(r); err != nil {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	result, err := readControlResponse(ctx, reader, r, redeem.Invite.OrgBinding != nil)
	if err != nil {
		return nil, err
	}
	if result.Event != "membership-result" || result.Data == nil || ValidateResult(r.Op, result.Data) != nil {
		return nil, fail("BAD_REQUEST")
	}
	if time.Now().After(deadline) {
		return nil, fail("AUTHORITY_UNREACHABLE")
	}
	return result.Data, nil
}

func identifyInvitePeer(ctx context.Context, encoder *json.Encoder, reader *controlReader, r Request, invite InviteV2) error {
	identify := inviteIdentify{V: r.V, Op: r.Op, RequestID: r.RequestID, Phase: "identify", Params: FetchParams{TailnetID: invite.TailnetID}}
	if err := encoder.Encode(identify); err != nil {
		return fail("AUTHORITY_UNREACHABLE")
	}
	result, err := readControlResponse(ctx, reader, r, true)
	if err != nil {
		return err
	}
	var peer invitePeer
	if result.Event != "invite-redeem-peer" || result.Code != "" || result.Message != "" || decodeParams(result.Data, &peer) != nil {
		return fail("BAD_REQUEST")
	}
	if peer.AuthorityDeviceID != invite.Authority.DeviceID || peer.TailnetID != invite.TailnetID {
		return fail("AUTHORITY_PIN_MISMATCH")
	}
	if ctx.Err() != nil {
		return fail("AUTHORITY_UNREACHABLE")
	}
	return nil
}

func readControlResponse(ctx context.Context, reader *controlReader, r Request, uidRedeem bool) (Response, error) {
	var result Response
	frame, received, readErr := reader.read()
	if readErr != nil {
		if ctx.Err() != nil {
			readErr = ctx.Err()
		}
		detail := outbound.ControlFailure(readErr)
		detail.BytesReceived = &received
		return result, &Error{Value: "AUTHORITY_UNREACHABLE", Detail: &detail}
	}
	if Decode(frame, &result) != nil {
		return result, fail("BAD_REQUEST")
	}
	if result.V != 1 {
		return result, fail("PEER_UPGRADE_REQUIRED")
	}
	if result.RequestID != r.RequestID || result.Op != r.Op {
		return result, fail("BAD_REQUEST")
	}
	if result.Event == "error" {
		if result.Code == "" || (uidRedeem && !validUIDRedeemError(result.Code)) {
			return result, fail("BAD_REQUEST")
		}
		return result, fail(result.Code)
	}
	return result, nil
}

func validUIDRedeemError(code string) bool {
	switch code {
	case "AUTHORITY_PIN_MISMATCH", "AUTHORITY_REQUIRED", "AUTHORITY_UNREACHABLE", "BAD_REQUEST", "INTERNAL",
		"INVITE_CONSUMED", "INVITE_EXPIRED", "INVITE_INVALID", "INVITE_VERSION_UNSUPPORTED", "MEMBER_CONFLICT",
		"MEMBER_REVOKED", "MEMBERSHIP_LIMIT_EXCEEDED", "MEMBERSHIP_NOT_INITIALIZED", "MEMBERSHIP_STORE_INVALID",
		"OPERATION_CONFLICT", "PEER_UPGRADE_REQUIRED":
		return true
	}
	return false
}

func (m *Manager) noteFailure(id string, generation uint64, code string) {
	m.mu.Lock()
	if m.detachGeneration[id] != generation {
		m.mu.Unlock()
		return
	}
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
	m.pollLocalDetaches()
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
