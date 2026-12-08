// Platform snapshot tests cover LAN without a default route, IPv6-only and no
// LAN without Android, external reachability or production device state.
package platform

import (
	"net"
	"net/netip"
	"testing"

	"tailscale.com/net/netmon"
)

const loopbackJSON = `{"name":"lo","index":1,"mtu":65536,"up":true,"loopback":true,"addrs":[{"ip":"127.0.0.1","prefixLen":8},{"ip":"::1","prefixLen":128}]}`

func TestInterfaceListLANWithoutDefaultRoute(t *testing.T) {
	payload := `[` + loopbackJSON + `,{"name":"wlan0","index":2,"mtu":1500,"up":true,"broadcast":true,"multicast":true,"addrs":[{"ip":"192.168.1.20","prefixLen":24}]}]`
	parsed, err := parseInterfaces(payload)
	if err != nil {
		t.Fatal(err)
	}
	interfaces := interfaceList(parsed)
	if len(interfaces) != 2 || interfaces[1].Name != "wlan0" || interfaces[1].AltAddrs[0].String() != "192.168.1.20/24" {
		t.Fatalf("interfaces=%+v", interfaces)
	}
	assertLoopback(t, interfaces[0])
}

func TestInterfaceListIPv6Only(t *testing.T) {
	payload := `[{"name":"wlan0","index":2,"mtu":1500,"up":true,"addrs":[{"ip":"fd00::20","prefixLen":64},{"ip":"fe80::20%wlan0","prefixLen":64}]}]`
	parsed, err := parseInterfaces(payload)
	if err != nil {
		t.Fatal(err)
	}
	interfaces := interfaceList(parsed)
	if len(interfaces) != 2 || len(interfaces[1].AltAddrs) != 2 {
		t.Fatalf("interfaces=%+v", interfaces)
	}
	if interfaces[1].AltAddrs[0].String() != "fd00::20/64" || interfaces[1].AltAddrs[1].String() != "fe80::20/64" {
		t.Fatalf("IPv6 addresses=%v", interfaces[1].AltAddrs)
	}
	var prefixes []netip.Prefix
	if err := (netmon.InterfaceList(interfaces)).ForeachInterface(func(item netmon.Interface, values []netip.Prefix) {
		if item.Name == "wlan0" {
			prefixes = values
		}
	}); err != nil {
		t.Fatal(err)
	}
	if len(prefixes) != 2 || prefixes[0] != netip.MustParsePrefix("fd00::20/64") || prefixes[1] != netip.MustParsePrefix("fe80::20/64") {
		t.Fatalf("netmon IPv6 prefixes=%v", prefixes)
	}
	assertLoopback(t, interfaces[0])
}

func TestInterfaceListNoLANAndLoopbackInput(t *testing.T) {
	parsed, err := parseInterfaces(`[` + loopbackJSON + `]`)
	if err != nil {
		t.Fatal(err)
	}
	interfaces := interfaceList(parsed)
	if len(interfaces) != 1 {
		t.Fatalf("interfaces=%+v", interfaces)
	}
	assertLoopback(t, interfaces[0])
	if got := interfaceList(nil); len(got) != 1 {
		t.Fatalf("uninjected interfaces=%+v", got)
	}
}

func TestParseInterfacesRejectsMalformedInput(t *testing.T) {
	for _, payload := range []string{`not-json`, `[{"name":"","index":2}]`, `[{"name":"wlan0","index":2,"addrs":[{"ip":"0.0.0.0","prefixLen":0}]}]`, `{"interfaces":[]}`} {
		if _, err := parseInterfaces(payload); err == nil {
			t.Fatalf("payload accepted: %s", payload)
		}
	}
}

func assertLoopback(t *testing.T, loop netmon.Interface) {
	t.Helper()
	if loop.Name != "lo" || loop.Flags&net.FlagUp == 0 || loop.Flags&net.FlagLoopback == 0 {
		t.Fatalf("loopback=%+v", loop)
	}
	if len(loop.AltAddrs) != 2 || loop.AltAddrs[0].String() != "127.0.0.1/8" || loop.AltAddrs[1].String() != "::1/128" {
		t.Fatalf("loopback addresses=%v", loop.AltAddrs)
	}
}
