package outbound

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"time"

	"tailscale.com/tailcfg"
)

func TestDiagnosticByteCountContext(t *testing.T) {
	for _, stage := range []string{"control", "derp", "sidecar"} {
		for _, cause := range causes {
			received := 33
			detail := Detail{Stage: stage, Cause: cause, Proxy: "configured", BytesReceived: &received}
			want := stage == "control" && (cause == "deadline-exceeded" || cause == "transport-failed")
			if detail.Valid() != want {
				t.Fatalf("byte count context accepted incorrectly: stage=%s cause=%s", stage, cause)
			}
		}
	}
}

func TestDiagnosticObservationsAreRequestScoped(t *testing.T) {
	d := &Diagnostics{}
	d.Logf("derphttp: CONNECT dial to stale.invalid:443: 407")
	o := d.Begin()
	defer o.Close()
	if got := o.Failure(context.DeadlineExceeded); got.Stage != "control" || len(got.Attempts) != 0 {
		t.Fatal("old failure crossed request boundary")
	}
	d.Logf("derphttp: CONNECT dial to relay.invalid:443: 407")
	other := d.Begin()
	defer other.Close()
	if other.Failure(context.DeadlineExceeded).Stage != "control" {
		t.Fatal("concurrent observer inherited prior failure")
	}
	o.Close()
	d.Logf("derphttp: CONNECT dial to relay.invalid:443: 200 OK")
	if o.Failure(context.DeadlineExceeded).Stage != "derp" {
		t.Fatal("closed observer changed")
	}
	if other.Failure(context.DeadlineExceeded).Stage != "control" {
		t.Fatal("successful CONNECT misclassified")
	}
}

func TestDiagnosticParsesStatusInsteadOfHostname(t *testing.T) {
	for _, status := range []string{"407", "401", "500"} {
		d := &Diagnostics{}
		o := d.Begin()
		d.Logf("derphttp: CONNECT dial to relay200.invalid:443: %s", status)
		if o.Failure(context.Canceled).Cause != "proxy-rejected" {
			t.Fatal("status confused with hostname")
		}
		o.Close()
	}
}

func TestDiagnosticPerNodeClassificationAndSafety(t *testing.T) {
	for _, tc := range []struct{ text, cause string }{
		{"407 fake-proxy-secret", "proxy-rejected"},
		{"lookup fake-proxy-secret: no such host", "dns-failed"},
		{"tls: failed to verify certificate fake-proxy-secret", "tls-failed"},
		{"i/o timeout fake-proxy-secret", "deadline-exceeded"},
		{"connection refused fake-proxy-secret", "connection-refused"},
		{"fake-proxy-secret", "transport-failed"},
	} {
		d := &Diagnostics{}
		o := d.Begin()
		d.Logf("derphttp: CONNECT dial to b.invalid:443: %s", tc.text)
		d.Logf("derphttp: CONNECT dial to a.invalid:443: %s", tc.text)
		detail := o.Failure(context.DeadlineExceeded)
		if !detail.Valid() || detail.Stage != "derp" || detail.Cause != tc.cause || len(detail.Attempts) != 2 || strings.Contains(detail.Message(), "fake-proxy-secret") {
			t.Fatalf("unsafe or absent classification: %+v", detail)
		}
		if detail.Attempts[0].Node != "a.invalid:443" || detail.Attempts[1].Cause != tc.cause {
			t.Fatal("unstable or missing attempts")
		}
		d.Logf("derphttp: CONNECT dial to a.invalid:443: 200 OK")
		detail = o.Failure(context.DeadlineExceeded)
		if detail.Stage != "control" || len(detail.Attempts) != 1 || detail.Attempts[0].Node != "b.invalid:443" {
			t.Fatal("success failed to clear only its own node")
		}
		o.Close()
	}
}

func TestDiagnosticRejectsCredentialBearingNode(t *testing.T) {
	d := &Diagnostics{}
	o := d.Begin()
	defer o.Close()
	d.Logf("derphttp: CONNECT dial to http://user:fake-proxy-secret@relay.invalid:443: 407")
	if detail := o.Failure(context.DeadlineExceeded); !detail.Valid() || len(detail.Attempts) != 0 || strings.Contains(detail.Message(), "fake-proxy-secret") {
		t.Fatal("unsafe node escaped")
	}
}

func TestDiagnosticProbeHasExplicitSourceAndSafeTLSCause(t *testing.T) {
	server := httptest.NewTLSServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}))
	defer server.Close()
	address := server.Listener.Addr().(*net.TCPAddr)
	region := &tailcfg.DERPRegion{RegionID: 1, Nodes: []*tailcfg.DERPNode{{
		HostName: "127.0.0.1", DERPPort: address.Port,
	}}}
	detail := ControlFailure(context.DeadlineExceeded)
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	detail.ProbeMissing(ctx, []*tailcfg.DERPRegion{region})
	if !detail.Valid() || len(detail.Attempts) != 1 || detail.Attempts[0].Cause != "tls-failed" || detail.Attempts[0].Source != "diagnostic-probe" {
		t.Fatalf("missing safe probe result: %+v", detail)
	}
	if !strings.Contains(detail.Message(), "diagnostic probe") {
		t.Fatal("probe indistinguishable from transport observation")
	}
}

func TestDiagnosticProbeRequiresBudgetAndSkipsKnownNodes(t *testing.T) {
	detail := ControlFailure(context.DeadlineExceeded)
	region := &tailcfg.DERPRegion{RegionID: 1, Nodes: []*tailcfg.DERPNode{{
		HostName: "unresolvable.invalid", DERPPort: 443,
	}}}
	detail.ProbeMissing(context.Background(), []*tailcfg.DERPRegion{region})
	if len(detail.Attempts) != 0 {
		t.Fatal("unbounded probe started")
	}
	detail.Attempts = []Attempt{{Node: "unresolvable.invalid:443", Cause: "proxy-rejected"}}
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	detail.ProbeMissing(ctx, []*tailcfg.DERPRegion{region})
	if len(detail.Attempts) != 1 || detail.Attempts[0].Source != "" {
		t.Fatal("known result was reprobed")
	}
}

func TestUnreachableTellsNetworkFromConfiguration(t *testing.T) {
	const list = "https://relay.example/map.json"
	get := func(err error) error { return &url.Error{Op: "Get", URL: list, Err: err} }
	for name, tt := range map[string]struct {
		err  error
		want bool
	}{
		"no name":            {get(&net.OpError{Op: "dial", Err: &net.DNSError{Err: "no such host", IsNotFound: true}}), true},
		"refused":            {get(&net.OpError{Op: "dial", Err: errors.New("connection refused")}), true},
		"no answer":          {get(context.DeadlineExceeded), true},
		"closed early":       {get(io.EOF), true},
		"proxy is offline":   {get(errors.New("Bad Gateway")), true},
		"busy server":        {errors.New("fetching " + list + ": 503 Service Unavailable"), true},
		"proxy wants login":  {get(errors.New("Proxy Authentication Required")), false},
		"handshake refused":  {get(&net.OpError{Op: "remote error", Err: errors.New("tls: bad certificate")}), false},
		"wrong address":      {errors.New("fetching " + list + ": 404 Not Found"), false},
		"unreadable content": {errors.New("invalid DERP map JSON from " + list), false},
		"no error":           {nil, false},
	} {
		if got := Unreachable(tt.err, list); got != tt.want {
			t.Errorf("%s: %v, want %v", name, got, tt.want)
		}
	}
}

func fetchOver(t *testing.T, client *http.Client, address string) error {
	t.Helper()
	response, err := client.Get(address)
	if err == nil {
		response.Body.Close()
		t.Fatal("the request succeeded")
	}
	return err
}

func TestUntrustedCoversEveryCertificateFailure(t *testing.T) {
	server := httptest.NewTLSServer(http.NotFoundHandler())
	defer server.Close()
	at := func(year int) func(*tls.Config) {
		return func(c *tls.Config) {
			c.Time = func() time.Time { return time.Date(year, 1, 1, 0, 0, 0, 0, time.UTC) }
		}
	}
	invalid := func(reason x509.InvalidReason) func(error) bool {
		return func(err error) bool {
			var target x509.CertificateInvalidError
			return errors.As(err, &target) && target.Reason == reason
		}
	}
	for name, tt := range map[string]struct {
		change func(*tls.Config)
		cause  func(error) bool
	}{
		"expired":       {at(2100), invalid(x509.Expired)},
		"not yet valid": {at(1960), invalid(x509.Expired)},
		"unknown issuer": {func(c *tls.Config) { c.RootCAs = x509.NewCertPool() }, func(err error) bool {
			var target x509.UnknownAuthorityError
			return errors.As(err, &target)
		}},
		"other host": {func(c *tls.Config) { c.ServerName = "relay.invalid" }, func(err error) bool {
			var target x509.HostnameError
			return errors.As(err, &target)
		}},
	} {
		t.Run(name, func(t *testing.T) {
			transport := server.Client().Transport.(*http.Transport).Clone()
			tt.change(transport.TLSClientConfig)
			defer transport.CloseIdleConnections()
			err := fetchOver(t, &http.Client{Transport: transport}, server.URL)
			if !tt.cause(err) {
				t.Fatalf("the server was refused for another reason: %v", err)
			}
			if !Untrusted(err) || Unreachable(err, server.URL) {
				t.Fatalf("untrusted %v, unreachable %v: %v", Untrusted(err), Unreachable(err, server.URL), err)
			}
		})
	}
}

func TestUntrustedCoversAnAnswerThatIsNotTLS(t *testing.T) {
	plain := httptest.NewServer(http.NotFoundHandler())
	defer plain.Close()
	other, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer other.Close()
	go func() {
		conn, err := other.Accept()
		if err != nil {
			return
		}
		defer conn.Close()
		_, _ = conn.Write([]byte("220 login first\r\n"))
		_, _ = io.Copy(io.Discard, conn)
	}()
	isHeader := func(err error) bool {
		var target tls.RecordHeaderError
		return errors.As(err, &target)
	}
	for name, tt := range map[string]struct {
		address string
		cause   func(error) bool
	}{
		"plain HTTP": {plain.Listener.Addr().String(), func(err error) bool { return errors.Is(err, http.ErrSchemeMismatch) }},
		"other text": {other.Addr().String(), isHeader},
	} {
		t.Run(name, func(t *testing.T) {
			client := &http.Client{Transport: &http.Transport{}, Timeout: 5 * time.Second}
			err := fetchOver(t, client, "https://"+tt.address)
			if !tt.cause(err) {
				t.Fatalf("the answer was refused for another reason: %v", err)
			}
			if !Untrusted(err) || Unreachable(err, "https://"+tt.address) {
				t.Fatalf("untrusted %v, unreachable %v: %v", Untrusted(err), Unreachable(err, ""), err)
			}
		})
	}
}

func TestOtherFailuresAreNotUntrusted(t *testing.T) {
	for _, err := range []error{
		nil, context.DeadlineExceeded, &net.OpError{Op: "dial", Err: errors.New("connection refused")},
		&net.OpError{Op: "remote error", Err: errors.New("tls: bad certificate")}, errors.New("404 Not Found"),
	} {
		if Untrusted(err) {
			t.Errorf("%v is untrusted", err)
		}
	}
}

func TestWithoutURLKeepsTheCauseOnly(t *testing.T) {
	const list = "https://someone@relay.example/map.json?token=private"
	for want, err := range map[string]error{
		"context deadline exceeded": &url.Error{Op: "Get", URL: list, Err: context.DeadlineExceeded},
		"503 Service Unavailable":   errors.New("fetching " + list + ": 503 Service Unavailable"),
		"no route":                  errors.New("no route"),
	} {
		if got := WithoutURL(err, list).Error(); got != want {
			t.Errorf("%q, want %q", got, want)
		}
	}
}
