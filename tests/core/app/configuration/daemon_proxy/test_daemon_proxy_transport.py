"""Focused tests for the stdlib urllib daemon proxy transport handler."""

from __future__ import annotations

import io
import ipaddress
import socket
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request
import urllib.response
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from mobe.core.app.configuration.daemon_proxy.transport import (
    DaemonProxyTransportError,
    proxy_handler,
)

LOOPBACK_V4 = str(ipaddress.IPv4Address(0x7F000001))
LOOPBACK_V4_ALT = str(ipaddress.IPv4Address(0x7F000002))
LOOPBACK_V6 = str(ipaddress.IPv6Address(1))
MAPPED_LOOPBACK_V6 = str(ipaddress.IPv6Address((0xFFFF << 32) | 0x7F000001))
UNSPECIFIED_V4 = str(ipaddress.IPv4Address(0))
UNSPECIFIED_V6 = str(ipaddress.IPv6Address(0))
MAPPED_UNSPECIFIED_V6 = str(ipaddress.IPv6Address(0xFFFF << 32))
REMOTE_TEST_V4 = str(ipaddress.IPv4Address(0xCB007101))


@pytest.fixture(scope="module", autouse=True)
def _warm_local_resolver() -> None:
    socket.getaddrinfo("localhost", 80, type=socket.SOCK_STREAM)


@dataclass(frozen=True)
class _Snapshot:
    value: str | None
    bypass_hosts: frozenset[str] = frozenset()

    def bypasses(self, host: str) -> bool:
        return host in self.bypass_hosts


def _start_server(tag: bytes) -> tuple[ThreadingHTTPServer, threading.Thread, list[tuple[str, str, str | None]]]:
    recorded: list[tuple[str, str, str | None]] = []

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return None

        def do_GET(self) -> None:
            recorded.append(("GET", self.path, self.headers.get("Host")))
            parsed = urllib.parse.urlsplit(self.path)
            params = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/redir" and "to" in params:
                self.send_response(302)
                self.send_header("Location", params["to"][0])
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(tag)))
            self.end_headers()
            self.wfile.write(tag)

        def do_CONNECT(self) -> None:
            recorded.append(("CONNECT", self.path, None))
            self.send_response(502, "secret-proxy-banner")
            self.end_headers()

    server = ThreadingHTTPServer((LOOPBACK_V4, 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, recorded


@pytest.fixture()
def servers():
    direct_srv, direct_thr, drec = _start_server(b"direct-ok")
    proxy_srv, proxy_thr, prec = _start_server(b"proxy-ok")
    try:
        yield (direct_srv.server_address, drec), (proxy_srv.server_address, prec)
    finally:
        for srv, thr in ((direct_srv, direct_thr), (proxy_srv, proxy_thr)):
            srv.shutdown()
            srv.server_close()
            thr.join(timeout=2.0)


def _stub_response(url: str) -> Any:
    resp = urllib.response.addinfourl(io.BytesIO(b"stub-ok"), {}, url, 200)
    resp.msg = "OK"
    return resp


class _RecordedDial:
    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.seen: list[tuple[str, str, str | None, str | None]] = []
        self.contexts: list[ssl.SSLContext | None] = []

    def __call__(self, connection: Any, req: urllib.request.Request, *, context=None) -> Any:
        self.seen.append((req.host, req.selector, req._tunnel_host, req.get_header("Host")))
        self.contexts.append(context)
        if self.error is not None:
            raise self.error
        return _stub_response(req.full_url)


def _recording_opener(monkeypatch, handler, dial=None):
    monkeypatch.setattr(handler, "do_open", dial or _RecordedDial())
    return urllib.request.build_opener(handler)


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        return None


class _SameOriginRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        return None if (old.scheme, old.netloc) != (new.scheme, new.netloc) else super().redirect_request(req, fp, code, msg, headers, newurl)


def test_off_and_custom_ignore_ambient_env_proxies(servers: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    ((dhost, dport), drec), ((phost, pport), prec) = servers
    poison = f"http://{phost}:{pport}"
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, poison)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    with urllib.request.build_opener(proxy_handler(_Snapshot("direct"))).open(f"http://{dhost}:{dport}/ok", timeout=2.0) as r:
        assert r.read() == b"direct-ok"
    assert len(drec) == 1 and prec == []
    with urllib.request.build_opener(proxy_handler(_Snapshot(poison))).open("http://remote.example/resource", timeout=2.0) as r:
        assert r.read() == b"proxy-ok"
    assert prec == [("GET", "http://remote.example/resource", "remote.example")]


def test_custom_proxy_https_connect_ipv6_and_tls_context(servers: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _, ((phost, pport), prec) = servers
    with pytest.raises(DaemonProxyTransportError) as exc_info:
        urllib.request.build_opener(proxy_handler(_Snapshot(f"http://{phost}:{pport}"))).open("https://remote.example:8443/secure", timeout=2.0)
    assert prec == [("CONNECT", "remote.example:8443", None)] and exc_info.value.__cause__ is None
    err_text = f"{exc_info.value} {exc_info.value.reason}"
    assert all(secret not in err_text for secret in (phost, str(pport), "remote.example", "secret-proxy-banner"))
    ctx = ssl.create_default_context()
    rec_https = _RecordedDial()
    with _recording_opener(monkeypatch, proxy_handler(_Snapshot(f"http://[{LOOPBACK_V6}]:8888"), context=ctx), rec_https).open("https://remote.example:8443/secure", timeout=2.0) as r:
        assert r.read() == b"stub-ok"
    assert rec_https.seen == [(f"[{LOOPBACK_V6}]:8888", "/secure", "remote.example:8443", "remote.example:8443")]
    assert rec_https.contexts == [ctx]


def test_mandatory_loopback_and_bypass_always_skip_proxy(servers: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    ((dhost, dport), drec), ((phost, pport), prec) = servers
    snap = _Snapshot(f"http://{phost}:{pport}", bypass_hosts=frozenset({"bypassed.example"}))
    opener = urllib.request.build_opener(proxy_handler(snap))
    for host in ("localhost", "LOCALHOST.", dhost):
        with opener.open(f"http://{host}:{dport}/ping", timeout=2.0) as resp:
            assert resp.read() == b"direct-ok"
    assert len(drec) == 3 and prec == []
    rec = _RecordedDial()
    stub = _recording_opener(monkeypatch, proxy_handler(snap), rec)
    for url in (f"http://sub.LOCALHOST.:{dport}/a", f"http://{LOOPBACK_V4_ALT}:8080/b", f"http://[{LOOPBACK_V6}]:8080/c", f"http://[{MAPPED_LOOPBACK_V6}]:8080/d", "http://BYPASSED.EXAMPLE./e"):
        with stub.open(url, timeout=2.0) as resp:
            assert resp.read() == b"stub-ok"
    assert all(host != f"{phost}:{pport}" for host, _sel, _tun, _hdr in rec.seen)


def test_redirects_preserve_restrictions_and_reroute_afresh(servers: Any) -> None:
    ((dhost, dport), drec), ((phost, pport), prec) = servers
    snap = _Snapshot(f"http://{phost}:{pport}")
    opener = urllib.request.build_opener(proxy_handler(snap))
    to_local = urllib.parse.quote(f"http://localhost:{dport}/landed", safe="")
    with opener.open(f"http://remote.example/redir?to={to_local}", timeout=2.0) as resp:
        assert resp.read() == b"direct-ok"
    assert prec[-1][0] == "GET" and drec[-1][1] == "/landed"
    to_remote = urllib.parse.quote("http://remote.example/after", safe="")
    with opener.open(f"http://{dhost}:{dport}/redir?to={to_remote}", timeout=2.0) as resp:
        assert resp.read() == b"proxy-ok"
    assert prec[-1] == ("GET", "http://remote.example/after", "remote.example")
    for redir_handler in (_RefuseRedirect(), _SameOriginRedirect()):
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.build_opener(redir_handler, proxy_handler(snap)).open(f"http://remote.example/redir?to={to_local}", timeout=2.0)
        assert err.value.code == 302
    same_target = urllib.parse.quote("http://remote.example/same", safe="")
    with urllib.request.build_opener(_SameOriginRedirect(), proxy_handler(snap)).open(f"http://remote.example/redir?to={same_target}", timeout=2.0) as resp:
        assert resp.read() == b"proxy-ok"


def test_local_detection_pins_loopback_rejects_mixed_and_preserves_remote_dns(servers: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    ((_dhost, dport), drec), ((phost, pport), prec) = servers
    snap = _Snapshot(f"http://{phost}:{pport}")
    answers = {"local-alias.example": [MAPPED_LOOPBACK_V6], "mixed.example": [LOOPBACK_V4, REMOTE_TEST_V4], "localhost": [REMOTE_TEST_V4]}

    def _fake_resolver(host: str) -> list[str]:
        if host in answers:
            return answers[host]
        raise OSError("local resolver cannot reach remote names")

    opener = urllib.request.build_opener(proxy_handler(snap, resolver=_fake_resolver))
    with opener.open(f"http://local-alias.example:{dport}/pinned", timeout=2.0) as resp:
        assert resp.read() == b"direct-ok"
    assert drec[-1] == ("GET", "/pinned", f"local-alias.example:{dport}") and prec == []
    with pytest.raises(DaemonProxyTransportError) as mixed_err:
        opener.open("http://mixed.example/x", timeout=2.0)
    assert mixed_err.value.category == "destination_mixed" and "mixed.example" not in str(mixed_err.value) and REMOTE_TEST_V4 not in str(mixed_err.value)
    with pytest.raises(DaemonProxyTransportError) as misdirected:
        opener.open(f"http://localhost:{dport}/x", timeout=2.0)
    assert misdirected.value.category == "destination_misdirected"
    with opener.open("http://remote.example/via-proxy", timeout=2.0) as resp:
        assert resp.read() == b"proxy-ok"
    assert prec == [("GET", "http://remote.example/via-proxy", "remote.example")]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("no dns")))
    rec = _RecordedDial()
    with _recording_opener(monkeypatch, proxy_handler(snap), rec).open("http://remote.example/no-dns", timeout=2.0) as r:
        assert r.read() == b"stub-ok"
    assert rec.seen[0][0] == f"{phost}:{pport}"


@pytest.mark.parametrize("bad_host", [str(0x7F000001), hex(0x7F000001), f"{0x7F}.{1}", ".".join(("0177", "0", "0", "1")), f"{LOOPBACK_V4}.", UNSPECIFIED_V4, f"[{UNSPECIFIED_V6}]", f"[{MAPPED_UNSPECIFIED_V6}]", "local%68ost"])
def test_rejects_ambiguous_and_unspecified_destinations(bad_host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(DaemonProxyTransportError) as exc_info:
        _recording_opener(monkeypatch, proxy_handler(_Snapshot("direct"))).open(f"http://{bad_host}/blocked", timeout=2.0)
    assert bad_host not in str(exc_info.value)


def test_unavailable_invalid_unreachable_and_redacted_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    def _never_resolve(host: str) -> list[str]:
        nonlocal called
        called = True
        return [LOOPBACK_V4]

    with pytest.raises(DaemonProxyTransportError) as u_err:
        _recording_opener(monkeypatch, proxy_handler(_Snapshot(None), resolver=_never_resolve)).open("http://remote.example/blocked", timeout=2.0)
    assert u_err.value.category == "proxy_unavailable" and not called
    for bad_proxy in (f"socks5://{LOOPBACK_V4}:1080", f"https://{LOOPBACK_V4}:8443", f"http://user:s3cret@{LOOPBACK_V4}:8080", f"http://{LOOPBACK_V4}:8080/extra", f"http://{LOOPBACK_V4}:8080?q=1", f"http://{LOOPBACK_V4}", f"http://{UNSPECIFIED_V4}:8080"):
        with pytest.raises(DaemonProxyTransportError) as i_err:
            _recording_opener(monkeypatch, proxy_handler(_Snapshot(bad_proxy))).open("http://remote.example/x", timeout=2.0)
        assert i_err.value.category == "proxy_invalid" and all(s not in str(i_err.value) for s in ("s3cret", "user", LOOPBACK_V4, UNSPECIFIED_V4, "remote.example"))
    for exc, expected_cat in ((urllib.error.URLError(ssl.SSLError("secret-cert-cn")), "tls_failed"), (urllib.error.URLError(TimeoutError("secret-timeout-host")), "proxy_timeout")):
        with pytest.raises(DaemonProxyTransportError) as r_err:
            _recording_opener(monkeypatch, proxy_handler(_Snapshot(f"http://{LOOPBACK_V4}:8080")), _RecordedDial(error=exc)).open("http://remote.example/x", timeout=2.0)
        assert r_err.value.category == expected_cat and "secret-" not in str(r_err.value)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((LOOPBACK_V4, 0))
        dead_port = int(sock.getsockname()[1])
    with pytest.raises(DaemonProxyTransportError) as d_err:
        urllib.request.build_opener(proxy_handler(_Snapshot(f"http://{LOOPBACK_V4}:{dead_port}"))).open("http://remote.example/no-fallback", timeout=1.0)
    assert d_err.value.category == "proxy_failed" and d_err.value.__cause__ is None and all(s not in str(d_err.value) for s in (LOOPBACK_V4, str(dead_port), "remote.example", "Connection refused"))


def test_home_policy_binds_system_source_and_keeps_local_alias_direct(servers, tmp_path, monkeypatch):
    from mobe.core.app.configuration.daemon_proxy import DaemonProxy
    from mobe.kernel import manysys, secure_private_directory

    ((direct_host, direct_port), direct), ((host, port), proxied) = servers
    home = secure_private_directory(tmp_path / "home", create=True)
    monkeypatch.setattr(manysys, "system_proxy_settings", lambda: {"https": f"http://{host}:{port}"})
    original = socket.getaddrinfo

    def resolver(name, *args, **kwargs):
        if name == "alias.example":
            name = direct_host
        if name == "upstream.example":
            raise socket.gaierror()
        return original(name, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolver)
    settings = DaemonProxy.for_home(home, environ={})
    assert settings.read_settings()["source"] == "system"
    with urllib.request.build_opener(settings.handler()).open(
        f"http://alias.example:{direct_port}/origin", timeout=2
    ) as result:
        assert result.read() == b"direct-ok"
    assert len(direct) == 1 and not proxied
    with urllib.request.build_opener(settings.handler()).open(
        "http://upstream.example/proxy", timeout=2
    ) as result:
        assert result.read() == b"proxy-ok"
    assert len(proxied) == 1


def test_invalid_proxy_authority_cannot_leak_parser_text(monkeypatch: pytest.MonkeyPatch):
    with pytest.raises(DaemonProxyTransportError) as error:
        handler = proxy_handler(_Snapshot("http://[private-invalid]:80"))
        _recording_opener(monkeypatch, handler).open("http://remote.example/")
    assert "private-invalid" not in str(error.value)


REFUSED, UNKNOWN_NAME = ConnectionRefusedError(61, "refused"), socket.gaierror(8, "name not known")
RESET, LATE = ConnectionResetError(54, "reset"), TimeoutError("timed out")


@pytest.mark.parametrize(("body", "errors", "tried", "expected"), [
    (b"token", [urllib.error.URLError(REFUSED)], 1, True),
    (b"token", [urllib.error.URLError(UNKNOWN_NAME)], 1, True),
    (b"token", [urllib.error.URLError(LATE)], 1, False),
    (b"token", [REFUSED], 1, False),
    (b"token", [urllib.error.URLError(REFUSED), urllib.error.URLError(REFUSED)], 2, True),
    (b"token", [urllib.error.URLError(REFUSED), RESET], 2, False),
    (b"token", [RESET, urllib.error.URLError(REFUSED)], 1, False),
    (b"token", [urllib.error.URLError(LATE), urllib.error.URLError(REFUSED)], 1, False),
    (None, [RESET, urllib.error.URLError(REFUSED)], 2, False),
])
def test_a_failure_says_whether_any_attempt_connected(body, errors, tried, expected, monkeypatch: pytest.MonkeyPatch):
    waiting = list(errors)
    addresses = [LOOPBACK_V4, LOOPBACK_V4_ALT][: len(errors)]
    handler = proxy_handler(_Snapshot("direct"), resolver=lambda _host: addresses)

    def dial(_connection, _req, *, context=None):
        raise waiting.pop(0)

    monkeypatch.setattr(handler, "do_open", dial)
    with pytest.raises(DaemonProxyTransportError) as caught:
        urllib.request.build_opener(handler).open("http://service.localhost/", body, timeout=2.0)
    assert len(errors) - len(waiting) == tried
    assert caught.value.not_connected is expected


def test_a_body_one_local_address_received_is_not_sent_to_the_next():
    received: list[tuple[str, bytes]] = []

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return None

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((self.server.server_address[0], body))
            self.close_connection = True

    class _SixServer(ThreadingHTTPServer):
        address_family = socket.AF_INET6

    first = ThreadingHTTPServer((LOOPBACK_V4, 0), _Handler)
    port = first.server_address[1]
    try:
        second = _SixServer((LOOPBACK_V6, port), _Handler)
    except BaseException:
        first.server_close()
        raise
    threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (first, second)]
    for thread in threads:
        thread.start()
    handler = proxy_handler(_Snapshot("direct"), resolver=lambda _host: [LOOPBACK_V4, LOOPBACK_V6])
    try:
        with pytest.raises(DaemonProxyTransportError) as caught:
            urllib.request.build_opener(handler).open(f"http://service.localhost:{port}/token", b"once", timeout=5.0)
    finally:
        for server, thread in zip((first, second), threads, strict=True):
            server.shutdown()
            server.server_close()
            thread.join(timeout=5.0)
    assert received == [(LOOPBACK_V4, b"once")]
    assert not caught.value.not_connected
