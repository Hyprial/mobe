package relay

import (
	"bytes"
	"encoding/json"
	"os"
	"strings"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/strictjson"
	"github.com/tailscale/tailcat"
	"tailscale.com/tailcfg"
	"tailscale.com/types/key"
)

func TestProbeResultsMatchContract(t *testing.T) {
	data, err := os.ReadFile("../../../../contract/sidecar-tailcat/relay-v1.jsonl")
	if err != nil {
		t.Fatal(err)
	}
	lines := bytes.Split(bytes.TrimSpace(data), []byte("\n"))
	failures := []error{errInvalid, errUnreachable, errCertificate, errForward}
	if len(lines) != 3+len(failures) {
		t.Fatalf("unexpected fixture count %d", len(lines))
	}
	for i, line := range lines {
		var got result
		if err := strictjson.Exact(line, &got); err != nil {
			t.Fatalf("result %d: %v", i, err)
		}
		encoded, err := json.Marshal(got)
		if err != nil || !bytes.Equal(encoded, line) {
			t.Fatalf("result %d did not round-trip", i)
		}
		if i >= 3 {
			if got.OK || got.Relay != nil || got.Error != failures[i-3].Error() {
				t.Fatalf("unexpected failure %d", i)
			}
			continue
		}
		if !got.OK || got.Relay == nil || got.Error != "" {
			t.Fatalf("unexpected success %d", i)
		}
		raw, err := json.Marshal(got.Relay)
		if err != nil {
			t.Fatal(err)
		}
		cfg, err := Parse(raw)
		if err != nil || *cfg != *got.Relay {
			t.Fatalf("invalid relay config %d", i)
		}
		region, err := cfg.Region()
		if err != nil || len(region.Nodes) != 1 || region.RegionID == 0 {
			t.Fatalf("want exactly one node for result %d", i)
		}
		node := region.Nodes[0]
		if node.InsecureForTests || node.RegionID != region.RegionID {
			t.Fatal("unsafe relay node")
		}
		switch i {
		case 0:
			if node.HostName != "relay.example.com" || node.IPv4 != "" || node.IPv6 != "" || node.CertName != "" || node.STUNPort != 3478 {
				t.Fatal("DNS and system trust must remain enabled")
			}
		case 1:
			if node.IPv4 != "203.0.113.10" || node.IPv6 != "none" || node.DERPPort != 8443 || node.STUNPort != 8443 || node.CertName != "sha256-raw:"+cfg.CertSHA256 {
				t.Fatal("missing IPv4, port or certificate pin")
			}
		case 2:
			if node.IPv4 != "none" || node.IPv6 != "2001:db8::1" || node.HostName != "[2001:db8::1]" || node.CertName != node.IPv6 || node.STUNPort != -1 {
				t.Fatal("expected IPv6 and disabled STUN")
			}
		}
		info := tailcat.ConnInfo{ServerPublic: tailcat.NodePublic{NodePublic: key.NewNode().Public()}, Region: []*tailcfg.DERPRegion{region}}
		parsed, err := tailcat.ParseAddr(info.Addr())
		if err != nil || parsed.RegionID != 0 || len(parsed.Region) != 1 || len(parsed.Region[0].Nodes) != 1 {
			t.Fatal("expected a self-contained address")
		}
		peer := parsed.Region[0].Nodes[0]
		if peer.HostName != node.HostName || peer.DERPPort != node.DERPPort || peer.CertName != node.CertName || peer.STUNPort != node.STUNPort || peer.InsecureForTests {
			t.Fatal("peer lost relay configuration")
		}
	}
}

func TestInvalidRelayConfig(t *testing.T) {
	for _, addr := range []string{"", "host", "host:0", "host:+80", "host:65536", "host:00443", "bad name:443", "user@host:443", "host/path:443", "https://host:443", "host:443?x", "[host]:443", "[::]:443", "[fe80::1%en0]:443", "[::ffff:127.0.0.1]:443", "255.999.0.1:443", "bad..name:443", "-host:443", strings.Repeat("a", 64) + ":443"} {
		if _, err := (Config{Address: addr}).Region(); err != errInvalid {
			t.Errorf("accepted malformed endpoint %q", addr)
		}
	}
	for _, raw := range []string{
		`null`, `{}`, `{"address":"host:443"}`, `{"address":"host:443","stunPort":null}`,
		`{"address":"host:443","stunPort":-1}`, `{"address":"host:443","stunPort":9999}`,
		`{"address":"host:443","stunPort":0,"certSHA256":""}`, `{"address":"host:443","stunPort":0,"certSHA256":"abc"}`,
		`{"address":"host:443","stunPort":0,"certSHA256":null}`, `{"address":"host:443","stunPort":0,"insecureForTests":true}`,
		`{"address":"host:443","stunPort":0,"address":"another:443"}`, `{"address":"host:443","StunPort":0}`,
	} {
		if _, err := Parse([]byte(raw)); err != errInvalid {
			t.Errorf("accepted invalid config %s", raw)
		}
	}
}
