package outbound

import (
	"net"
	"net/http"
	"net/url"
	"testing"

	"tailscale.com/tailcfg"
)

func TestSnapshotAndBypass(t *testing.T) {
	env := map[string]string{"HTTPS_PROXY": "http://user:secret@proxy.invalid:8080", "https_proxy": "http://ignored.invalid", "NO_PROXY": "bypass.invalid,127.0.0.1,localhost,::1"}
	p := newPolicy(func(k string) string { return env[k] })
	env["HTTPS_PROXY"] = "http://changed.invalid"
	for _, host := range []string{"bypass.invalid", "127.0.0.1", "localhost", "[::1]"} {
		u, _ := url.Parse("https://" + host)
		got, err := p.proxy(&http.Request{URL: u})
		if err != nil || got != nil {
			t.Fatalf("bypass %s: %v %v", host, got, err)
		}
	}
	u, _ := url.Parse("https://control.invalid")
	got, err := p.proxy(&http.Request{URL: u})
	if err != nil || got.String() != "http://proxy.invalid:8080" {
		t.Fatalf("snapshot: %v %v", got, err)
	}
	auth, _ := p.authHeader(got)
	if auth != "Basic dXNlcjpzZWNyZXQ=" {
		t.Fatal("authentication lost")
	}
}

func TestMalformedProxyIsSecretSafe(t *testing.T) {
	for _, raw := range []string{"http://user:secret@%", "socks5://user:secret@host", "http://user:secret@host/path"} {
		p := newPolicy(func(k string) string {
			if k == "HTTPS_PROXY" {
				return raw
			}
			return ""
		})
		if p.err == nil || p.err.Error() != "outbound proxy configuration is invalid" {
			t.Fatal("invalid configuration was not safely rejected")
		}
	}
}

func TestNodeProxyClassificationHonoursNoProxy(t *testing.T) {
	env := map[string]string{"HTTPS_PROXY": "http://proxy.invalid:8080", "NO_PROXY": "direct.invalid"}
	p := newPolicy(func(k string) string { return env[k] })
	if !p.proxiesNode(&tailcfg.DERPNode{HostName: "relay.invalid"}) {
		t.Fatal("proxied node classified as direct")
	}
	if p.proxiesNode(&tailcfg.DERPNode{HostName: "direct.invalid", DERPPort: 8443}) {
		t.Fatal("NO_PROXY node classified as proxied")
	}
	unset := newPolicy(func(string) string { return "" })
	if unset.proxiesNode(&tailcfg.DERPNode{HostName: "relay.invalid"}) {
		t.Fatal("node classified as proxied without any proxy configuration")
	}
}

func TestManagedRouteUsesExactHostsAndMandatoryBypass(t *testing.T) {
	endpoint := "http://proxy.invalid:8080"
	env := map[string]string{
		"MOBE_PROXY": endpoint, "HTTP_PROXY": endpoint, "HTTPS_PROXY": endpoint,
		"NO_PROXY": "exact.invalid,.group.invalid",
	}
	p := newPolicy(func(k string) string { return env[k] })
	for _, tc := range []struct {
		host string
		via  bool
	}{
		{"exact.invalid", false}, {"exact.invalid.", false}, {"nested.exact.invalid", true},
		{"group.invalid", true}, {"nested.group.invalid", false}, {"notgroup.invalid", true},
		{"localhost.", false}, {"app.localhost", false}, {"relay.invalid", true},
		{net.IPv4(127, 1, 2, 3).String(), false}, {net.IPv6loopback.String(), false},
		{"RELAY.GROUP.INVALID.", false}, {"LOCALHOST", false},
	} {
		req := &http.Request{URL: &url.URL{Scheme: "https", Host: net.JoinHostPort(tc.host, "443")}}
		proxy, err := p.proxy(req)
		if err != nil || (proxy != nil) != tc.via {
			t.Errorf("map route for %s should use proxy %v", tc.host, tc.via)
		}
		if p.proxiesNode(&tailcfg.DERPNode{HostName: tc.host}) != tc.via {
			t.Errorf("DERP route for %s should use proxy %v", tc.host, tc.via)
		}
	}
}

func TestManagedLaunchRejectsInconsistentRoute(t *testing.T) {
	endpoint := "http://proxy.invalid:8080"
	for _, env := range []map[string]string{
		{"MOBE_PROXY": endpoint},
		{"MOBE_PROXY": endpoint, "HTTP_PROXY": endpoint, "HTTPS_PROXY": "http://other.invalid:8080"},
		{"MOBE_PROXY": "direct", "HTTPS_PROXY": endpoint},
	} {
		p := newPolicy(func(k string) string { return env[k] })
		if p.err == nil {
			t.Fatal("inconsistent launch snapshot accepted")
		}
	}
	direct := newPolicy(func(k string) string {
		if k == "MOBE_PROXY" {
			return "direct"
		}
		return ""
	})
	if direct.err != nil || direct.proxiesNode(&tailcfg.DERPNode{HostName: "relay.invalid"}) {
		t.Fatal("direct launch did not stay direct")
	}
}

func TestManagedDesktopExceptions(t *testing.T) {
	const endpoint = "http://proxy.invalid:8080"
	env := map[string]string{"MOBE_PROXY": endpoint, "HTTP_PROXY": endpoint, "HTTPS_PROXY": endpoint, "NO_PROXY": "<local>,192.0.2.0/24"}
	p := newPolicy(func(key string) string { return env[key] })
	for host, via := range map[string]bool{"printer": false, "printer.lan": true, "192.0.2.7": false, "198.51.100.7": true, "2001:db8::1": true} {
		dest := &url.URL{Scheme: "https", Host: net.JoinHostPort(host, "443")}
		proxy, err := p.proxy(&http.Request{URL: dest})
		if err != nil || (proxy != nil) != via || p.proxiesNode(&tailcfg.DERPNode{HostName: host}) != via {
			t.Errorf("unexpected managed proxy for %s", host)
		}
	}
	delete(env, "NO_PROXY")
	if !newPolicy(func(key string) string { return env[key] }).proxiesNode(&tailcfg.DERPNode{HostName: "printer"}) {
		t.Fatal("a simple hostname still needs a proxy without the exception")
	}
}
