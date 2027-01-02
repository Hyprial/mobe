// Service mappings and inbound port exposures for Engine.
//
// Decision record (inbound exposure admission):
//   - Identity-carrying and restricted exposures fail closed: a connection
//     whose authenticated peer key cannot be established is closed and never
//     forwarded to a local target.
//   - Exposure admission is checked twice on each accepted connection: once
//     before dialing the local target, and again under e.mu against the
//     current gate before any PROXY header or payload can reach the target.
//     Register the pending dial under the same lock as the first decision.
//     Revocation cancels that dial even when the peer is granted access again.
//     Connections rejected by either check increment deniedCount so shrinking
//     a key set or revoking a member cannot race a fresh connection past the
//     gate without accounting.
//   - In-place re-exposure on the same port with identical target and
//     proxyProtocol atomically replaces the gate under e.mu and closes every
//     active pair no longer admitted by the new gate.
package engine

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"net/netip"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/exposuregate"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/mobileipc"
	"tailscale.com/types/key"
)

var serviceName = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,62}$`)
var deviceIdentifier = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$`)

const (
	// MaxServiceConnections is the per-mapping cap across active and in-flight
	// local connections. Excess local callers are closed before a Tailcat dial.
	MaxServiceConnections   = 64
	serviceAcceptBackoffMin = 5 * time.Millisecond
	serviceAcceptBackoffMax = time.Second
)

// ServiceRequest is the private, validated map-service payload. Address stays
// in memory and is deliberately absent from ServiceMapping.
type ServiceRequest struct {
	Name             string
	DeviceID         string
	Address          string
	ServerPublic     string
	RemotePort       int
	RecordGeneration int
	LocalPort        int
}

// ServiceMapping is the complete non-secret observation returned on the wire.
type ServiceMapping struct {
	Name              string
	DeviceID          string
	RemotePort        int
	RecordGeneration  int
	LocalPort         int
	ActiveConnections int
	Path              string
	PathDetail        *string
	ObservedAtMs      *int64
	LastDialState     string
	LastDialMs        *float64
	LastError         *string
	LastErrorAtMs     *int64
}

type mappedService struct {
	request  ServiceRequest
	mapping  ServiceMapping
	listener net.Listener
	lease    *clientLease
	cancel   context.CancelFunc
	pairs    map[*connPair]struct{}
	pending  int
}

func validateServiceRequest(request ServiceRequest) error {
	if !serviceName.MatchString(request.Name) || !deviceIdentifier.MatchString(request.DeviceID) {
		return fmt.Errorf("%w: invalid service identity", ErrBadInput)
	}
	if request.RemotePort < 1 || request.RemotePort > 65535 || request.RecordGeneration < 1 ||
		(request.LocalPort != 0 && (request.LocalPort < 1024 || request.LocalPort > 65535)) {
		return fmt.Errorf("%w: invalid service port or generation", ErrBadInput)
	}
	info, err := parseClientAddress(request.Address)
	if err != nil {
		return err
	}
	if info.ServerPublic.String() != request.ServerPublic {
		return fmt.Errorf("%w: tailcat address does not match serverPublic", ErrBadInput)
	}
	return nil
}

func sameServiceRequest(existing ServiceRequest, requested ServiceRequest, actualPort int) bool {
	return existing.Name == requested.Name && existing.DeviceID == requested.DeviceID &&
		existing.Address == requested.Address && existing.ServerPublic == requested.ServerPublic &&
		existing.RemotePort == requested.RemotePort &&
		existing.RecordGeneration == requested.RecordGeneration &&
		(requested.LocalPort == 0 || requested.LocalPort == actualPort)
}

// MapService binds one literal loopback listener. It does not dial until a
// local connection arrives, so a successful map reports unknown upstream
// health and path rather than inventing readiness.
func (e *Engine) MapService(request ServiceRequest) (ServiceMapping, error) {
	e.mu.Lock()
	if !e.up {
		e.mu.Unlock()
		return ServiceMapping{}, ErrNotUp
	}
	e.mu.Unlock()
	if err := validateServiceRequest(request); err != nil {
		return ServiceMapping{}, err
	}
	e.mu.Lock()
	if !e.up {
		e.mu.Unlock()
		return ServiceMapping{}, ErrNotUp
	}
	if !e.permitsAddressLocked(request.Address) {
		e.mu.Unlock()
		return ServiceMapping{}, ErrPeerUnknown
	}
	if existing := e.services[request.Name]; existing != nil {
		if sameServiceRequest(existing.request, request, existing.mapping.LocalPort) {
			result := cloneServiceMapping(existing.mapping)
			e.mu.Unlock()
			return result, nil
		}
		e.mu.Unlock()
		return ServiceMapping{}, fmt.Errorf("%w: service name already has a different binding", ErrBadInput)
	}
	listener, err := net.Listen("tcp4", "127.0.0.1:"+strconv.Itoa(request.LocalPort))
	if err != nil {
		e.mu.Unlock()
		return ServiceMapping{}, ErrPortInUse
	}
	localPort := listener.Addr().(*net.TCPAddr).Port
	lease, err := e.acquireClientLocked(request.Address)
	if err != nil {
		_ = listener.Close()
		e.mu.Unlock()
		return ServiceMapping{}, err
	}
	ctx, cancel := context.WithCancel(e.ctx)
	service := &mappedService{
		request: request, listener: listener, lease: lease,
		cancel: cancel, pairs: make(map[*connPair]struct{}),
		mapping: ServiceMapping{
			Name: request.Name, DeviceID: request.DeviceID,
			RemotePort: request.RemotePort, RecordGeneration: request.RecordGeneration,
			LocalPort: localPort, Path: "unknown", LastDialState: "unknown",
		},
	}
	e.services[request.Name] = service
	e.wg.Add(1)
	result := cloneServiceMapping(service.mapping)
	e.mu.Unlock()
	go e.acceptService(ctx, service)
	return result, nil
}

// UnmapService is idempotent: removed says whether a listener existed.
func (e *Engine) UnmapService(name string) (bool, error) {
	e.mu.Lock()
	if !e.up {
		e.mu.Unlock()
		return false, ErrNotUp
	}
	service := e.services[name]
	if service == nil {
		e.mu.Unlock()
		return false, nil
	}
	e.unmapServiceLocked(name, service)
	e.mu.Unlock()
	return true, nil
}

func (e *Engine) unmapServiceLocked(name string, service *mappedService) {
	delete(e.services, name)
	service.cancel()
	_ = service.listener.Close()
	for pair := range service.pairs {
		pair.close()
	}
	e.releaseClientLocked(service.lease)
}

// ServiceStatus returns name-sorted immutable copies and never mixes service
// listeners into peer Status.
func (e *Engine) ServiceStatus() ([]ServiceMapping, error) {
	e.mu.Lock()
	defer e.mu.Unlock()
	if !e.up {
		return nil, ErrNotUp
	}
	result := make([]ServiceMapping, 0, len(e.services))
	for _, service := range e.services {
		result = append(result, cloneServiceMapping(service.mapping))
	}
	sort.Slice(result, func(i, j int) bool { return result[i].Name < result[j].Name })
	return result, nil
}

func cloneServiceMapping(value ServiceMapping) ServiceMapping {
	result := value
	if value.PathDetail != nil {
		copy := *value.PathDetail
		result.PathDetail = &copy
	}
	if value.ObservedAtMs != nil {
		copy := *value.ObservedAtMs
		result.ObservedAtMs = &copy
	}
	if value.LastDialMs != nil {
		copy := *value.LastDialMs
		result.LastDialMs = &copy
	}
	if value.LastError != nil {
		copy := *value.LastError
		result.LastError = &copy
	}
	if value.LastErrorAtMs != nil {
		copy := *value.LastErrorAtMs
		result.LastErrorAtMs = &copy
	}
	return result
}

func (e *Engine) acceptService(ctx context.Context, service *mappedService) {
	defer e.wg.Done()
	backoff := serviceAcceptBackoffMin
	for {
		local, err := service.listener.Accept()
		if err != nil {
			if ctx.Err() != nil {
				return
			}
			var temporary interface{ Temporary() bool }
			if errors.As(err, &temporary) && temporary.Temporary() {
				timer := time.NewTimer(backoff)
				select {
				case <-ctx.Done():
					if !timer.Stop() {
						<-timer.C
					}
					return
				case <-timer.C:
				}
				backoff *= 2
				if backoff > serviceAcceptBackoffMax {
					backoff = serviceAcceptBackoffMax
				}
				continue
			}
			now := time.Now().UnixMilli()
			message := "service listener failed"
			e.mu.Lock()
			if e.up && e.services[service.request.Name] == service {
				service.mapping.LastDialState = "error"
				service.mapping.LastError = &message
				service.mapping.LastErrorAtMs = &now
			}
			e.mu.Unlock()
			return
		}
		backoff = serviceAcceptBackoffMin
		e.mu.Lock()
		if !e.up || e.services[service.request.Name] != service || !e.permitsAddressLocked(service.request.Address) {
			e.mu.Unlock()
			_ = local.Close()
			return
		}
		if service.mapping.ActiveConnections+service.pending >= MaxServiceConnections {
			e.mu.Unlock()
			_ = local.Close()
			continue
		}
		service.pending++
		e.wg.Add(1)
		e.mu.Unlock()
		go func() {
			defer e.wg.Done()
			e.handleServiceConnection(ctx, service, local)
		}()
	}
}

func (e *Engine) handleServiceConnection(ctx context.Context, service *mappedService, local net.Conn) {
	e.mu.Lock()
	allowed := e.permitsAddressLocked(service.request.Address)
	if !allowed && service.pending > 0 {
		service.pending--
	}
	e.mu.Unlock()
	if !allowed {
		local.Close()
		return
	}
	started := time.Now()
	if hook := e.serviceDialStartedForTest; hook != nil {
		hook(service.request.Name)
	}
	dialCtx, cancel := context.WithTimeout(ctx, dialTimeout)
	remote, err := e.dialTCPPort(dialCtx, service.lease, uint16(service.request.RemotePort))
	cancel()
	duration := float64(time.Since(started)) / float64(time.Millisecond)
	now := time.Now().UnixMilli()
	e.mu.Lock()
	if service.pending > 0 {
		service.pending--
	}
	if !e.up || e.services[service.request.Name] != service || !e.permitsAddressLocked(service.request.Address) {
		e.mu.Unlock()
		_ = local.Close()
		if remote != nil {
			_ = remote.Close()
		}
		return
	}
	service.mapping.LastDialMs = &duration
	if err != nil {
		message := "service dial failed"
		service.mapping.LastDialState = "error"
		service.mapping.LastError = &message
		service.mapping.LastErrorAtMs = &now
		e.mu.Unlock()
		_ = local.Close()
		return
	}
	service.mapping.LastDialState = "ok"
	service.mapping.ActiveConnections++
	pair := &connPair{left: local, right: remote}
	service.pairs[pair] = struct{}{}
	e.mu.Unlock()
	e.splice(pair, func(_ spliceResult) {
		e.mu.Lock()
		delete(service.pairs, pair)
		if service.mapping.ActiveConnections > 0 {
			service.mapping.ActiveConnections--
		}
		e.mu.Unlock()
	})
}

// Expose listens on the Tailcat server port and proxies each connection
// to target. With proxyProtocol "v2" a PROXY v2 header precedes the
// stream: source is the peer's Tailcat IP and TLV 0xE0 carries the
// peer's nodekey text. Re-exposing an active port with the same target
// and proxyProtocol updates its admission gate in place and closes any
// established connections no longer admitted by the new gate.
func (e *Engine) Expose(ctx context.Context, exposure Exposure) (Exposure, error) {
	if strings.HasPrefix(exposure.Target, "local:") {
		return Exposure{}, ErrBadInput
	}
	mode := exposure.Admission
	if mode == "" {
		mode = exposuregate.ModeAllow
	}
	gate, err := exposuregate.NewWithExpiries(mode, exposure.Keys, exposure.KeyExpiresAtMs)
	if err != nil {
		msg := strings.TrimPrefix(err.Error(), exposuregate.ErrBadInput.Error()+": ")
		return Exposure{}, fmt.Errorf("%w: %s", ErrBadInput, msg)
	}
	exposure.Admission = mode
	if exposure.Keys != nil {
		exposure.Keys = append([]string(nil), exposure.Keys...)
	}
	exposure.KeyExpiresAtMs = append([]int64(nil), exposure.KeyExpiresAtMs...)

	e.mu.Lock()
	if !e.up {
		e.mu.Unlock()
		return Exposure{}, ErrNotUp
	}
	if e.membership != nil && mode == AdmissionAny {
		e.mu.Unlock()
		return Exposure{}, ErrBadInput
	}
	if e.mobileExposed[exposure.Port] != nil {
		e.mu.Unlock()
		return Exposure{}, ErrPortInUse
	}
	if existing := e.exposed[exposure.Port]; existing != nil {
		if existing.exposure.Target != exposure.Target || existing.exposure.ProxyProtocol != exposure.ProxyProtocol {
			e.mu.Unlock()
			return Exposure{}, ErrPortInUse
		}
		if existing.exposure.Admission == AdmissionAny || mode == AdmissionAny {
			same := existing.exposure.Admission == AdmissionAny && mode == AdmissionAny
			current := existing.exposure
			e.mu.Unlock()
			if same {
				return current, nil
			}
			return Exposure{}, ErrPortInUse
		}
		if existing.exposure.Admission == mode && (mode == exposuregate.ModeAllow || existing.gate.SameKeys(gate)) {
			current := existing.exposure
			e.mu.Unlock()
			return current, nil
		}
		previous := existing.gate
		existing.exposure = exposure
		existing.gate = gate
		for pair := range existing.pairs {
			if !e.admitsExposureLocked(gate, pair.peerKey, !pair.peerKey.IsZero()) ||
				!pair.applyExpiry(previous, gate) {
				e.disconnected.Add(1)
				pair.close()
			}
		}
		e.mu.Unlock()
		return exposure, nil
	}
	server := e.server
	e.mu.Unlock()

	listenCtx, cancel := context.WithTimeout(ctx, 30*time.Second)
	listener, err := server.Listen(listenCtx, "tcp", ":"+strconv.Itoa(exposure.Port))
	cancel()
	if err != nil {
		if strings.Contains(err.Error(), "already in use") {
			return Exposure{}, ErrPortInUse
		}
		return Exposure{}, fmt.Errorf("listen on tailcat port %d: %w", exposure.Port, err)
	}
	e.mu.Lock()
	if !e.up {
		e.mu.Unlock()
		_ = listener.Close()
		return Exposure{}, ErrNotUp
	}
	if e.exposed[exposure.Port] != nil || e.mobileExposed[exposure.Port] != nil {
		e.mu.Unlock()
		_ = listener.Close()
		return Exposure{}, ErrPortInUse
	}
	acceptCtx, acceptCancel := context.WithCancel(e.ctx)
	exposed := &exposedPort{
		exposure: exposure, gate: gate, listener: listener,
		cancel: acceptCancel, pairs: make(map[*connPair]struct{}),
	}
	e.exposed[exposure.Port] = exposed
	e.wg.Add(1)
	e.mu.Unlock()
	go e.acceptExposure(acceptCtx, exposed)
	return exposure, nil
}

// Unexpose tears down an exposed port.
func (e *Engine) Unexpose(port int) error {
	e.mu.Lock()
	if !e.up {
		e.mu.Unlock()
		return ErrNotUp
	}
	exposed := e.exposed[port]
	if exposed == nil {
		e.mu.Unlock()
		return ErrPortInUse
	}
	delete(e.exposed, port)
	exposed.cancel()
	_ = exposed.listener.Close()
	for pair := range exposed.pairs {
		pair.close()
	}
	e.mu.Unlock()
	return nil
}

// PeerKey resolves the node public key of the peer behind addr, an
// ip:port as seen by an exposed target.
func (e *Engine) PeerKey(addr string) (found bool, public string, err error) {
	e.mu.Lock()
	if !e.up {
		e.mu.Unlock()
		return false, "", ErrNotUp
	}
	server := e.server
	e.mu.Unlock()
	ap, err := netip.ParseAddrPort(addr)
	if err != nil {
		return false, "", fmt.Errorf("%w: addr must be an IP:port", ErrBadInput)
	}
	pub, ok := server.PeerKey(&net.TCPAddr{IP: ap.Addr().AsSlice(), Port: int(ap.Port())})
	if !ok {
		return false, "", nil
	}
	return true, pub.String(), nil
}

func (e *Engine) acceptExposure(ctx context.Context, exposed *exposedPort) {
	defer e.wg.Done()
	for {
		remote, err := exposed.listener.Accept()
		if err != nil {
			return
		}
		e.mu.Lock()
		if !e.up || e.exposed[exposed.exposure.Port] != exposed {
			e.mu.Unlock()
			_ = remote.Close()
			return
		}
		e.wg.Add(1)
		e.mu.Unlock()
		go func(conn net.Conn) {
			defer e.wg.Done()
			e.handleExposure(ctx, exposed, conn)
		}(remote)
	}
}

func (e *Engine) handleExposure(ctx context.Context, exposed *exposedPort, remote net.Conn) {
	pub, havePub := e.inboundPeerKey(remote)
	dialer := net.Dialer{Timeout: dialTimeout}
	e.forwardExposure(ctx, exposed, remote, pub, havePub, &dialer)
}

type exposureDialer interface {
	DialContext(context.Context, string, string) (net.Conn, error)
}

func (e *Engine) forwardExposure(ctx context.Context, exposed *exposedPort, remote net.Conn, pub key.NodePublic, havePub bool, dialer exposureDialer) {
	dialCtx, cancel := context.WithCancel(ctx)
	defer cancel()
	pair := &connPair{left: remote, peerKey: pub, cancelDial: cancel}
	e.mu.Lock()
	port := exposed.exposure.Port
	target := exposed.exposure.Target
	proxy := exposed.exposure.ProxyProtocol == "v2"
	if !e.up || e.exposed[port] != exposed || (proxy && !havePub) ||
		!e.admitsExposureLocked(exposed.gate, pub, havePub) || !pair.applyExpiry(exposuregate.Gate{}, exposed.gate) {
		e.mu.Unlock()
		e.deniedCount.Add(1)
		pair.close()
		return
	}
	exposed.pairs[pair] = struct{}{}
	e.mu.Unlock()
	defer func() {
		e.mu.Lock()
		delete(exposed.pairs, pair)
		e.mu.Unlock()
		pair.close()
	}()

	network, address := splitTarget(target)
	local, err := dialer.DialContext(dialCtx, network, address)
	if err != nil {
		return
	}
	e.mu.Lock()
	if !pair.finishDial(dialCtx, local) {
		e.mu.Unlock()
		_ = local.Close()
		return
	}
	admitted := e.up && e.exposed[port] == exposed && e.admitsExposureLocked(exposed.gate, pub, havePub) &&
		pair.applyExpiry(exposuregate.Gate{}, exposed.gate)
	e.mu.Unlock()
	if !admitted {
		e.deniedCount.Add(1)
		return
	}
	if proxy {
		header, err := buildProxyV2Header(remote.RemoteAddr(), remote.LocalAddr(), port, pub.String())
		if err != nil {
			return
		}
		if n, err := local.Write(header); err != nil || n != len(header) {
			return
		}
	}
	collectSplice(pair, io.Copy)
}

func (p *connPair) finishDial(ctx context.Context, local net.Conn) bool {
	if (p.dialExpiry != nil && !p.dialExpiry.Stop()) || ctx.Err() != nil {
		return false
	}
	p.dialExpiry = nil
	p.cancelDial = nil
	p.right = local
	return true
}

func (p *connPair) applyExpiry(previous, current exposuregate.Gate) bool {
	before := previous.Deadline(p.peerKey)
	if !before.IsZero() && !time.Now().Before(before) {
		return false
	}
	deadline := current.Deadline(p.peerKey)
	if deadline.Equal(before) {
		return true
	}
	if p.right == nil {
		if p.cancelDial == nil || (p.dialExpiry != nil && !p.dialExpiry.Stop()) {
			return false
		}
		p.dialExpiry = nil
		if !deadline.IsZero() {
			p.dialExpiry = time.AfterFunc(time.Until(deadline), p.cancelDial)
		}
		return true
	}
	return p.left.SetDeadline(deadline) == nil && p.right.SetDeadline(deadline) == nil
}

var proxyV2Signature = [12]byte{0x0d, 0x0a, 0x0d, 0x0a, 0x00, 0x0d, 0x0a, 0x51, 0x55, 0x49, 0x54, 0x0a}

// buildProxyV2Header builds a PROXY v2 header for an accepted Tailcat
// connection. Tailcat addresses are IPv6, so the header always uses the
// TCP6 family (version 2 PROXY command 0x21, TCP over IPv6 0x21); TLV
// 0xE0 carries the peer nodekey text.
func buildProxyV2Header(source, destination net.Addr, port int, peerKeyText string) ([]byte, error) {
	sourceAP, err := addrToAddrPort(source)
	if err != nil {
		return nil, err
	}
	destinationAP, err := addrToAddrPort(destination)
	if err != nil {
		return nil, err
	}
	destinationAP = netip.AddrPortFrom(destinationAP.Addr(), uint16(port))
	tlv := []byte(peerKeyText)
	payloadLength := 36 + 3 + len(tlv)
	if payloadLength > 65535 {
		return nil, errors.New("PROXY v2 TLV is too large")
	}
	header := make([]byte, 16, 16+payloadLength)
	copy(header[:12], proxyV2Signature[:])
	header[12] = 0x21
	header[13] = 0x21
	binary.BigEndian.PutUint16(header[14:16], uint16(payloadLength))
	as16 := sourceAP.Addr().As16()
	header = append(header, as16[:]...)
	ad16 := destinationAP.Addr().As16()
	header = append(header, ad16[:]...)
	ports := make([]byte, 4)
	binary.BigEndian.PutUint16(ports[:2], sourceAP.Port())
	binary.BigEndian.PutUint16(ports[2:], destinationAP.Port())
	header = append(header, ports...)
	header = append(header, 0xe0, byte(len(tlv)>>8), byte(len(tlv)))
	header = append(header, tlv...)
	return header, nil
}

func addrToAddrPort(addr net.Addr) (netip.AddrPort, error) {
	switch a := addr.(type) {
	case *net.TCPAddr:
		return a.AddrPort(), nil
	case *net.UDPAddr:
		return a.AddrPort(), nil
	default:
		return netip.AddrPort{}, fmt.Errorf("unexpected address type %T", addr)
	}
}

type MobileExposure struct {
	Port          int
	Target        string
	ProxyProtocol string
}

type mobileExposure struct {
	exposure MobileExposure
	listener net.Listener
	cancel   context.CancelFunc
	done     chan struct{}
	streams  map[net.Conn]*connPair
}

func (m *mobileExposure) close() {
	m.cancel()
	_ = m.listener.Close()
	for remote, pair := range m.streams {
		if pair == nil {
			_ = remote.Close()
		} else {
			pair.close()
		}
	}
}

func (e *Engine) mobilePortConflictLocked(port int) bool {
	return port == e.peerPort || (e.control != nil && port == e.controlPort) || e.exposed[port] != nil
}

func (e *Engine) MobileExpose(ctx context.Context, port int, target string) (MobileExposure, error) {
	if port < 1024 || port > 65535 {
		return MobileExposure{}, fmt.Errorf("%w: mobile port must be 1024..65535", ErrBadInput)
	}
	if err := mobileipc.Validate(target); err != nil {
		return MobileExposure{}, fmt.Errorf("%w: %s", ErrBadInput, err.Error())
	}
	e.mu.Lock()
	if !e.up {
		e.mu.Unlock()
		return MobileExposure{}, ErrNotUp
	}
	if e.mobilePortConflictLocked(port) {
		e.mu.Unlock()
		return MobileExposure{}, ErrPortInUse
	}
	if existing := e.mobileExposed[port]; existing != nil {
		same := existing.exposure.Target == target
		e.mu.Unlock()
		if same {
			return MobileExposure{Port: port, Target: target, ProxyProtocol: "v2"}, nil
		}
		return MobileExposure{}, ErrPortInUse
	}
	server := e.server
	e.mu.Unlock()

	listenCtx, cancel := context.WithTimeout(ctx, 30*time.Second)
	listener, err := server.Listen(listenCtx, "tcp", ":"+strconv.Itoa(port))
	cancel()
	if err != nil {
		if strings.Contains(err.Error(), "already in use") {
			return MobileExposure{}, ErrPortInUse
		}
		return MobileExposure{}, fmt.Errorf("listen on mobile port %d: %w", port, err)
	}
	e.mu.Lock()
	if !e.up || e.server != server || e.mobilePortConflictLocked(port) {
		notUp := !e.up || e.server != server
		e.mu.Unlock()
		_ = listener.Close()
		if notUp {
			return MobileExposure{}, ErrNotUp
		}
		return MobileExposure{}, ErrPortInUse
	}
	if existing := e.mobileExposed[port]; existing != nil {
		same := existing.exposure.Target == target
		e.mu.Unlock()
		_ = listener.Close()
		if same {
			return MobileExposure{Port: port, Target: target, ProxyProtocol: "v2"}, nil
		}
		return MobileExposure{}, ErrPortInUse
	}
	acceptCtx, acceptCancel := context.WithCancel(e.ctx)
	exposed := &mobileExposure{
		exposure: MobileExposure{Port: port, Target: target, ProxyProtocol: "v2"},
		listener: listener, cancel: acceptCancel, done: make(chan struct{}), streams: make(map[net.Conn]*connPair),
	}
	e.mobileExposed[port] = exposed
	e.wg.Add(1)
	e.mu.Unlock()
	go e.acceptMobileExposure(acceptCtx, exposed)
	return MobileExposure{Port: port, Target: target, ProxyProtocol: "v2"}, nil
}

func (e *Engine) MobileUnexpose(port int) error {
	e.mu.Lock()
	if !e.up {
		e.mu.Unlock()
		return ErrNotUp
	}
	exposed := e.mobileExposed[port]
	if exposed == nil {
		e.mu.Unlock()
		return ErrPortInUse
	}
	delete(e.mobileExposed, port)
	exposed.close()
	e.mu.Unlock()
	<-exposed.done
	return nil
}

func (e *Engine) acceptMobileExposure(ctx context.Context, exposed *mobileExposure) {
	defer e.wg.Done()
	defer close(exposed.done)
	var workers sync.WaitGroup
	defer workers.Wait()
	for {
		remote, err := exposed.listener.Accept()
		if err != nil {
			return
		}
		e.mu.Lock()
		if !e.up || e.mobileExposed[exposed.exposure.Port] != exposed {
			e.mu.Unlock()
			_ = remote.Close()
			return
		}
		exposed.streams[remote] = nil
		e.mu.Unlock()
		workers.Go(func() { e.handleMobileExposure(ctx, exposed, remote) })
	}
}

func (e *Engine) handleMobileExposure(ctx context.Context, exposed *mobileExposure, remote net.Conn) {
	defer func() {
		_ = remote.Close()
		e.mu.Lock()
		delete(exposed.streams, remote)
		e.mu.Unlock()
	}()
	pub, havePub := e.inboundPeerKey(remote)
	if !havePub || pub.IsZero() {
		e.deniedCount.Add(1)
		return
	}
	e.forwardMobileExposure(ctx, exposed, remote, pub, mobileipc.Dial)
}

func (e *Engine) forwardMobileExposure(ctx context.Context, exposed *mobileExposure, remote net.Conn, pub key.NodePublic, dial func(context.Context, string) (net.Conn, error)) {
	port := exposed.exposure.Port
	header, err := buildProxyV2Header(remote.RemoteAddr(), remote.LocalAddr(), port, pub.String())
	if err != nil {
		return
	}
	local, err := dial(ctx, exposed.exposure.Target)
	if err != nil {
		return
	}
	pair := &connPair{left: remote, right: local, peerKey: pub}
	defer pair.close()
	e.mu.Lock()
	if ctx.Err() != nil || !e.up || e.mobileExposed[port] != exposed {
		e.mu.Unlock()
		return
	}
	exposed.streams[remote] = pair
	e.mu.Unlock()

	if err := local.SetWriteDeadline(time.Now().Add(dialTimeout)); err != nil || ctx.Err() != nil {
		return
	}
	n, err := local.Write(header)
	if err != nil || n != len(header) || local.SetWriteDeadline(time.Time{}) != nil || ctx.Err() != nil {
		return
	}
	collectSplice(pair, io.Copy)
}
