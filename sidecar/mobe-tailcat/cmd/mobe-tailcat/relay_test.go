package main

import (
	"bytes"
	"fmt"
	"net"
	"strconv"
	"strings"
	"testing"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/labrelay"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/strictjson"
)

func TestProbeRelayForwardsBothWays(t *testing.T) {
	server := labrelay.Start(t).Config()
	address := net.JoinHostPort(server.Host, strconv.Itoa(server.DERPPort))
	input := fmt.Sprintf(`{"address":%q}`, address)
	var out, diagnostics bytes.Buffer
	if rc := run([]string{"probe-relay"}, strings.NewReader(input), &out, &diagnostics); rc != 0 {
		t.Fatalf("probe-relay exited %d, want 0 for a working local relay", rc)
	}
	var result struct {
		OK    bool `json:"ok"`
		Relay struct {
			Address    string `json:"address"`
			CertSHA256 string `json:"certSHA256"`
			STUNPort   int    `json:"stunPort"`
		} `json:"relay"`
	}
	if err := strictjson.Exact(out.Bytes(), &result); err != nil || !result.OK || result.Relay.Address != address || len(result.Relay.CertSHA256) != 64 {
		t.Fatalf("expected only a validated relay with a pinned certificate: %v", err)
	}
	if diagnostics.Len() != 0 {
		t.Fatal("probe produced unexpected diagnostics")
	}
}

func TestProbeRelayRejectsUnsafeInput(t *testing.T) {
	for _, input := range []string{
		`null`, `{"Address":"secret:443"}`, `{"address":"secret:443","address":"second:443"}`,
		`{"address":"secret:443","insecureForTests":true}`, `{"address":"https://secret:443"}`,
		`{"address":"secret:443"} {}`, strings.Repeat(" ", 4096) + `{"address":"secret:443"}`,
	} {
		var out, diagnostics bytes.Buffer
		rc := run([]string{"probe-relay"}, strings.NewReader(input), &out, &diagnostics)
		if rc != 1 || out.String() != "{\"ok\":false,\"error\":\"INVALID_RELAY\"}\n" || diagnostics.Len() != 0 {
			t.Fatal("expected a bounded error without echoing input")
		}
	}
	var out, diagnostics bytes.Buffer
	if rc := run([]string{"probe-relay", "secret:443"}, strings.NewReader(""), &out, &diagnostics); rc != 2 || out.Len() != 0 || strings.Contains(diagnostics.String(), "secret") {
		t.Fatal("relay addresses must not be accepted or echoed in argv")
	}
}
