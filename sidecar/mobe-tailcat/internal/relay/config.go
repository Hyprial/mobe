// Package relay builds the single-region configuration shared by the one-shot
// probe and the forwarding sidecar. A zero STUN port records an unanswered
// probe and must not turn into the implicit port 3478 in a DERP map.
// derphttp uses HostName verbatim in the HTTPS URL only on port 443.
// Keep the socket and certificate IPs bare even when the URL needs brackets.
package relay

import (
	"encoding/json"
	"errors"
	"net"
	"net/netip"
	"regexp"
	"strconv"
	"strings"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/strictjson"
	"tailscale.com/tailcfg"
)

type Config struct {
	Address    string `json:"address"`
	CertSHA256 string `json:"certSHA256,omitempty"`
	STUNPort   int    `json:"stunPort"`
}

var (
	errInvalid = errors.New("INVALID_RELAY")
	label      = regexp.MustCompile(`^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$`)
	pin        = regexp.MustCompile(`^[0-9a-f]{64}$`)
)

func endpoint(address string) (string, int, error) {
	host, raw, err := net.SplitHostPort(address)
	port, parseErr := strconv.ParseUint(raw, 10, 16)
	if err != nil || parseErr != nil || port == 0 || raw != strconv.Itoa(int(port)) || net.JoinHostPort(host, raw) != address {
		return "", 0, errInvalid
	}
	if ip, err := netip.ParseAddr(host); err == nil {
		if ip.Zone() != "" || ip.Is4In6() || ip.IsUnspecified() || ip.IsMulticast() {
			return "", 0, errInvalid
		}
	} else {
		if len(host) > 253 || strings.Trim(host, "0123456789.") == "" {
			return "", 0, errInvalid
		}
		for _, part := range strings.Split(host, ".") {
			if !label.MatchString(part) {
				return "", 0, errInvalid
			}
		}
	}
	return host, int(port), nil
}

func Parse(data json.RawMessage) (*Config, error) {
	var cfg Config
	if err := strictjson.Exact(data, &cfg); err != nil {
		return nil, errInvalid
	}
	if cfg.CertSHA256 == "" {
		var fields map[string]json.RawMessage
		if json.Unmarshal(data, &fields) != nil || fields["certSHA256"] != nil {
			return nil, errInvalid
		}
	}
	if _, err := cfg.Region(); err != nil {
		return nil, err
	}
	return &cfg, nil
}

func (c Config) Region() (*tailcfg.DERPRegion, error) {
	host, port, err := endpoint(c.Address)
	if err != nil || (c.CertSHA256 != "" && !pin.MatchString(c.CertSHA256)) || (c.STUNPort != 0 && c.STUNPort != 3478 && c.STUNPort != port) {
		return nil, errInvalid
	}
	node := &tailcfg.DERPNode{Name: "1a", RegionID: 1, HostName: host, DERPPort: port, STUNPort: c.STUNPort}
	if node.STUNPort == 0 {
		node.STUNPort = -1
	}
	if c.CertSHA256 != "" {
		node.CertName = "sha256-raw:" + c.CertSHA256
	}
	if ip, err := netip.ParseAddr(host); err == nil {
		if ip.Is4() {
			node.IPv4, node.IPv6 = host, "none"
		} else {
			node.IPv4, node.IPv6 = "none", host
			if port == 443 {
				node.HostName = "[" + host + "]"
				if node.CertName == "" {
					node.CertName = host
				}
			}
		}
	}
	return &tailcfg.DERPRegion{RegionID: 1, RegionCode: "relay", RegionName: "Relay", Nodes: []*tailcfg.DERPNode{node}}, nil
}
