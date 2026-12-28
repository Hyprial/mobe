// Probe uses fresh DERP identities. Both clients must finish registration
// before sending, otherwise a packet to the second identity can be dropped.
// Only a verified self-signature permits first-use pinning. No application
// data is sent on the failed system-trust connection. Use outbound's launch
// policy with the same host as derphttp and distinguish proxy TLS failures
// from errors after CONNECT. The one-shot command owns the process logger.
package relay

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"log"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"strconv"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/outbound"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/strictjson"
	"tailscale.com/derp"
	"tailscale.com/derp/derphttp"
	"tailscale.com/feature/buildfeatures"
	"tailscale.com/net/netmon"
	"tailscale.com/net/stun"
	"tailscale.com/tailcfg"
	"tailscale.com/types/key"
	"tailscale.com/types/logger"
)

var (
	errCertificate = errors.New("RELAY_CERTIFICATE_INVALID")
	errUnreachable = errors.New("RELAY_UNREACHABLE")
	errForward     = errors.New("RELAY_FORWARD_FAILED")
)

type result struct {
	OK    bool    `json:"ok"`
	Relay *Config `json:"relay,omitempty"`
	Error string  `json:"error,omitempty"`
}

func Run(ctx context.Context, stdin io.Reader, stdout io.Writer) int {
	defer log.SetOutput(log.Writer())
	log.SetOutput(io.Discard)
	var request struct {
		Address string `json:"address"`
	}
	const maxInput = 4096
	data, err := io.ReadAll(io.LimitReader(stdin, maxInput+1))
	var cfg *Config
	if err != nil || len(data) > maxInput || strictjson.Exact(data, &request) != nil {
		err = errInvalid
	} else {
		cfg, err = probe(ctx, request.Address)
	}
	r := result{OK: err == nil, Relay: cfg}
	if err != nil {
		r.Error = err.Error()
	}
	if json.NewEncoder(stdout).Encode(r) != nil || err != nil {
		return 1
	}
	return 0
}

func probe(parent context.Context, address string) (*Config, error) {
	host, port, err := endpoint(address)
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithTimeout(parent, 8*time.Second)
	defer cancel()
	cfg := Config{Address: address}
	region, err := cfg.Region()
	if err != nil {
		return nil, err
	}
	cfg.CertSHA256, err = certificate(ctx, address, host, region.Nodes[0].HostName)
	if ctx.Err() != nil {
		return nil, errUnreachable
	}
	if err != nil {
		return nil, err
	}
	region, err = cfg.Region()
	if err != nil {
		return nil, err
	}
	err = forward(ctx, region)
	if ctx.Err() != nil {
		return nil, errUnreachable
	}
	if err != nil {
		return nil, err
	}
	cfg.STUNPort = stunPort(ctx, host, port, responds)
	if parent.Err() != nil {
		return nil, errUnreachable
	}
	return &cfg, nil
}

func (c Config) ForwardRegion() (*tailcfg.DERPRegion, error) {
	region, err := c.Region()
	if err != nil {
		return nil, err
	}
	if _, _, err := route(region.Nodes[0].HostName); err != nil {
		return nil, err
	}
	return region, nil
}

func route(nodeHost string) (*http.Transport, *url.URL, error) {
	if outbound.Validate() != nil || os.Getenv("TS_DEBUG_USE_DERP_HTTP") != "" || os.Getenv("TS_DEBUG_DERP_WS_CLIENT") != "" || os.Getenv("TS_DEBUG_ADDR") != "" || os.Getenv("SSLKEYLOGFILE") != "" {
		return nil, nil, errUnreachable
	}
	base, ok := http.DefaultClient.Transport.(*http.Transport)
	if !ok || base == nil || base.Proxy == nil || nodeHost == "" {
		return nil, nil, errUnreachable
	}
	proxy, err := base.Proxy(&http.Request{URL: &url.URL{Scheme: "https", Host: nodeHost, Path: "/"}})
	if err != nil || proxy != nil && (!buildfeatures.HasUseProxy || nodeHost[0] == '[') {
		return nil, nil, errUnreachable
	}
	return base, proxy, nil
}

func certificate(ctx context.Context, address, host, nodeHost string) (string, error) {
	base, proxy, err := route(nodeHost)
	if err != nil {
		return "", err
	}
	atTarget := proxy == nil
	transport := &http.Transport{
		Proxy:                 http.ProxyURL(proxy),
		GetProxyConnectHeader: base.GetProxyConnectHeader,
		OnProxyConnectResponse: func(_ context.Context, _ *url.URL, _ *http.Request, res *http.Response) error {
			atTarget = res.StatusCode == http.StatusOK
			return nil
		},
	}
	conn, err := transport.NewClientConn(ctx, "https", address)
	if err == nil {
		conn.Close()
		return "", nil
	}
	var failure *tls.CertificateVerificationError
	if !atTarget || !errors.As(err, &failure) || len(failure.UnverifiedCertificates) == 0 {
		return "", errUnreachable
	}
	return selfSignedPin(failure.UnverifiedCertificates[0], host)
}

func selfSignedPin(leaf *x509.Certificate, host string) (string, error) {
	if !bytes.Equal(leaf.RawSubject, leaf.RawIssuer) || leaf.CheckSignature(leaf.SignatureAlgorithm, leaf.RawTBSCertificate, leaf.Signature) != nil {
		return "", errCertificate
	}
	roots := x509.NewCertPool()
	roots.AddCert(leaf)
	opts := x509.VerifyOptions{Roots: roots}
	if _, err := netip.ParseAddr(host); err != nil {
		opts.DNSName = host
	}
	if _, err := leaf.Verify(opts); err != nil {
		return "", errCertificate
	}
	digest := sha256.Sum256(leaf.Raw)
	return hex.EncodeToString(digest[:]), nil
}

func forward(ctx context.Context, region *tailcfg.DERPRegion) error {
	keys := [2]key.NodePrivate{key.NewNode(), key.NewNode()}
	var clients [2]packetClient
	for i, k := range keys {
		client := derphttp.NewRegionClient(k, logger.Discard, netmon.NewStatic(), func() *tailcfg.DERPRegion { return region })
		defer client.Close()
		stop := context.AfterFunc(ctx, func() { client.Close() })
		defer stop()
		if err := client.Connect(ctx); err != nil {
			return errForward
		}
		if state, ok := client.TLSConnectionState(); !ok || state == nil || !state.HandshakeComplete {
			return errCertificate
		}
		message, err := client.Recv()
		if _, ok := message.(derp.ServerInfoMessage); !ok || err != nil {
			return errForward
		}
		clients[i] = client
	}
	return exchange(ctx, clients, [2]key.NodePublic{keys[0].Public(), keys[1].Public()})
}

type packetClient interface {
	Send(key.NodePublic, []byte) error
	Recv() (derp.ReceivedMessage, error)
}

func exchange(ctx context.Context, clients [2]packetClient, peers [2]key.NodePublic) error {
	for i, from := range clients {
		var payload [16]byte
		rand.Read(payload[:])
		if err := from.Send(peers[1-i], payload[:]); err != nil {
			return errForward
		}
		for {
			message, err := clients[1-i].Recv()
			if err != nil || ctx.Err() != nil {
				return errForward
			}
			if packet, ok := message.(derp.ReceivedPacket); ok && packet.Source == peers[i] && bytes.Equal(packet.Data, payload[:]) {
				break
			}
		}
	}
	return nil
}

func stunPort(ctx context.Context, host string, port int, test func(context.Context, string) bool) int {
	if test(ctx, net.JoinHostPort(host, "3478")) {
		return 3478
	}
	if port != 3478 && test(ctx, net.JoinHostPort(host, strconv.Itoa(port))) {
		return port
	}
	return 0
}

func responds(parent context.Context, address string) bool {
	ctx, cancel := context.WithTimeout(parent, 500*time.Millisecond)
	defer cancel()
	results := make(chan bool, 2)
	for _, network := range []string{"udp4", "udp6"} {
		go func() { results <- binding(ctx, network, address) }()
	}
	first := <-results
	if first {
		cancel()
	}
	return <-results || first
}

func binding(ctx context.Context, network, address string) bool {
	conn, err := (&net.Dialer{}).DialContext(ctx, network, address)
	if err != nil {
		return false
	}
	defer conn.Close()
	stop := context.AfterFunc(ctx, func() { conn.Close() })
	defer stop()
	deadline, _ := ctx.Deadline()
	if err := conn.SetDeadline(deadline); err != nil {
		return false
	}
	id := stun.NewTxID()
	if _, err := conn.Write(stun.Request(id)); err != nil {
		return false
	}
	var buf [2048]byte
	for {
		n, err := conn.Read(buf[:])
		if err != nil {
			return false
		}
		got, addr, err := stun.ParseResponse(buf[:n])
		if err == nil && got == id && addr.IsValid() {
			return true
		}
	}
}
