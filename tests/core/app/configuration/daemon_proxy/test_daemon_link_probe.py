# Decision record (N7 daemon proxy link test, 2026-12-12):
# - Exercise DaemonProxy.test and probe.run_link_test exclusively offline via
#   internal probe seams, synthetic HTTPS handlers, loopback-only fake CONNECT
#   servers, and ipaddress-built synthetic IPs without real network calls or
#   global monkeypatching.
# - Cover real Request.set_proxy (where has_proxy() is False for HTTPS),
#   verdict rules, error categories, response bounds, active-home lease drain
#   after timeout, late-dial prevention, non-blocking handle close, verified
#   TLS defaults, and built-in pinned local SNI handling.
"""Focused offline tests for the daemon proxy link test."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import ipaddress
import json
import ssl
import threading
import time
from typing import Any
import urllib.request
import urllib.response

import pytest

from mobe.core.app.configuration.daemon_proxy import (
    DaemonProxy, ProxyUnavailableError, RevisionConflict, StoreUnavailable, probe,
)
from mobe.core.app.configuration.daemon_proxy.probe import MAX_RESPONSE_BYTES, PROBE_HOST, PROBE_URL
from mobe.core.app.configuration.daemon_proxy.store import MAX_REVISION
from mobe.core.app.configuration.daemon_proxy.transport import DaemonProxyHandler
from mobe.kernel import secure_private_directory

LOOPBACK_V4 = str(ipaddress.IPv4Address(0x7F000001))
PRIVATE_V4 = str(ipaddress.IPv4Address(0x0A000001))
TESTNET_V4 = str(ipaddress.IPv4Address(0xCB007101))
PUB_DIRECT_V4 = str(ipaddress.IPv4Address(0x5DB8D822))
PUB_PROXY_V4 = str(ipaddress.IPv4Address(0x01010101))
_PUB_V6 = ipaddress.IPv6Address((0x2606 << 112) | (0x4700 << 96) | (0x4700 << 80) | 0x1111)
PUB_V6_EXP, PUB_V6_CAN = _PUB_V6.exploded, str(_PUB_V6)
LEG_KEYS = frozenset({"status", "elapsedMs", "usedProxy", "exitAddress", "location"})


def _body(ip_text: str, loc: str | None = "US", extra: str = "") -> bytes:
    lines = ["fl=1", f"h={PROBE_HOST}", f"ip={ip_text}"]
    if loc is not None:
        lines.append(f"loc={loc}")
    if extra:
        lines.append(extra)
    return ("\n".join(lines) + "\n").encode("utf-8")


def _resp(url: str, body: bytes, status: int = 200, hdrs: dict[str, str] | None = None) -> Any:
    resp = urllib.response.addinfourl(io.BytesIO(body), hdrs or {}, url, status)
    resp.msg = "OK"
    return resp


class _StubHTTPS(urllib.request.HTTPSHandler):
    def __init__(self, handler: Any) -> None:
        super().__init__()
        self._handler = handler

    def https_open(self, req: urllib.request.Request) -> Any:
        return self._handler(req)


def _patch(mp: pytest.MonkeyPatch, https_factory: Any, *, resolver: Any = None, timeout: float | None = None) -> None:
    res = (lambda _h: ()) if resolver is None else resolver
    def _dial(route, connection, request, **kwargs):
        handler = https_factory("direct" if route._snapshot.value == "direct" else "through")
        if isinstance(handler, _StubHTTPS):
            return handler.https_open(request)
        return handler.do_open(connection, request, **kwargs)

    mp.setattr(probe, "_local_addresses", res)
    mp.setattr(DaemonProxyHandler, "do_open", _dial)
    if timeout is not None:
        mp.setattr(probe, "PROBE_TIMEOUT_SECONDS", timeout)


def _proxy(tmp_path, name: str = "home", *, custom: bool = False, no_proxy: list[str] | None = None) -> DaemonProxy:
    p = DaemonProxy(secure_private_directory(tmp_path / name, create=True), environ={}, system=lambda: {})
    if custom:
        p.set(expected_revision=0, mode="custom", endpoint="http://proxy.example:8080", no_proxy=no_proxy or [])
    return p


def _assert_leg(leg: dict[str, Any]) -> None:
    assert {"status", "elapsedMs", "usedProxy"} <= set(leg) <= LEG_KEYS
    assert type(leg["elapsedMs"]) is int and 0 <= leg["elapsedMs"] <= 5000 and type(leg["usedProxy"]) is bool


def test_direct_control_success_does_not_mask_proxy_failure(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str | None, bool]] = []

    def _https(leg: str) -> urllib.request.HTTPSHandler:
        def _handle(req: urllib.request.Request) -> Any:
            calls.append((leg, req._tunnel_host, req.has_proxy()))
            if leg == "through":
                raise ConnectionRefusedError("proxy down")
            return _resp(req.full_url, _body(PUB_DIRECT_V4, "US"))

        return _StubHTTPS(_handle)

    _patch(monkeypatch, _https)
    res = _proxy(tmp_path, custom=True).test(expected_revision=1)
    assert set(res) == {"revision", "route", "direct", "through", "verdict"}
    assert res["revision"] == 1 and res["route"] == "proxy" and res["verdict"] == "failed"
    _assert_leg(res["direct"])
    _assert_leg(res["through"])
    assert res["direct"]["status"] == "ok" and res["direct"]["usedProxy"] is False
    assert res["direct"]["exitAddress"] == PUB_DIRECT_V4 and res["direct"]["location"] == "US"
    assert res["through"]["status"] == "network_error" and res["through"]["usedProxy"] is False
    assert "exitAddress" not in res["through"] and "location" not in res["through"]
    assert len(calls) == 2 and ("through", PROBE_HOST, False) in calls


def test_direct_route_omits_through_for_success_and_failure(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://ambient.example:9000")
    monkeypatch.setenv("ALL_PROXY", "http://ambient.example:9000")
    seen, fail = [], False

    def _https(leg: str) -> urllib.request.HTTPSHandler:
        def _handle(req: urllib.request.Request) -> Any:
            seen.append((leg, req._tunnel_host))
            if fail:
                raise TimeoutError("direct timed out")
            return _resp(req.full_url, _body(PUB_DIRECT_V4, "JP"))

        return _StubHTTPS(_handle)

    _patch(monkeypatch, _https)
    p = _proxy(tmp_path)
    ok = p.test(expected_revision=0)
    assert set(ok) == {"revision", "route", "direct", "verdict"} and ok["route"] == "direct" and ok["verdict"] == "direct"
    assert ok["direct"]["usedProxy"] is False and ok["direct"]["exitAddress"] == PUB_DIRECT_V4
    assert ok["direct"]["location"] == "JP" and seen == [("direct", None)]
    fail = True
    failed = p.test(expected_revision=0)
    assert set(failed) == {"revision", "route", "direct", "verdict"} and failed["verdict"] == "failed"
    assert failed["direct"]["status"] == "timeout" and "exitAddress" not in failed["direct"]


def test_proxy_working_same_exit_and_visible_control_failure(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    mode, seen_has_proxy = "diff", []

    def _https(leg: str) -> urllib.request.HTTPSHandler:
        def _handle(req: urllib.request.Request) -> Any:
            if leg == "through":
                seen_has_proxy.append(req.has_proxy())
            if mode == "diff":
                return _resp(req.full_url, _body(PUB_DIRECT_V4 if leg == "direct" else PUB_PROXY_V4, "SG"))
            if mode == "ctrl_fail":
                if leg == "direct":
                    raise TimeoutError("control blocked")
                return _resp(req.full_url, _body(PUB_PROXY_V4, "DE"))
            if mode == "same_v6":
                return _resp(req.full_url, _body(PUB_V6_EXP if leg == "direct" else PUB_V6_CAN, "GB"))
            return _resp(req.full_url, _body(PRIVATE_V4 if leg == "direct" else TESTNET_V4, "US"))

        return _StubHTTPS(_handle)

    _patch(monkeypatch, _https)
    p = _proxy(tmp_path, custom=True)
    w = p.test(expected_revision=1)
    assert w["verdict"] == "working" and w["through"]["usedProxy"] is True and seen_has_proxy == [False]
    assert w["direct"]["exitAddress"] == PUB_DIRECT_V4 and w["through"]["exitAddress"] == PUB_PROXY_V4
    mode = "ctrl_fail"
    c = p.test(expected_revision=1)
    assert c["verdict"] == "working" and c["direct"]["status"] == "timeout" and c["through"]["usedProxy"] is True
    mode = "same_v6"
    s = p.test(expected_revision=1)
    assert s["verdict"] == "same_exit" and s["direct"]["exitAddress"] == PUB_V6_CAN and s["through"]["exitAddress"] == PUB_V6_CAN
    mode = "non_pub"
    n = p.test(expected_revision=1)
    assert n["verdict"] == "working" and "exitAddress" not in n["direct"] and "exitAddress" not in n["through"]


def test_proxy_bypassed_by_no_proxy_loopback_or_cleared_tunnel(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    clear = False

    def _https(_leg: str) -> urllib.request.HTTPSHandler:
        def _handle(req: urllib.request.Request) -> Any:
            if clear:
                req._tunnel_host = None
            return _resp(req.full_url, _body(PUB_DIRECT_V4, "US"))

        return _StubHTTPS(_handle)

    _patch(monkeypatch, _https)
    p = _proxy(tmp_path, custom=True, no_proxy=[".cloudflare.com"])
    r1 = p.test(expected_revision=1)
    assert r1["route"] == "proxy" and r1["verdict"] == "bypassed" and r1["through"]["usedProxy"] is False
    p.set(expected_revision=1, mode="custom", endpoint="http://proxy.example:8080", no_proxy=[])
    clear = True
    r2 = p.test(expected_revision=2)
    assert r2["verdict"] == "bypassed" and r2["through"]["usedProxy"] is False
    clear = False
    _patch(monkeypatch, _https, resolver=lambda _h: (LOOPBACK_V4,))
    r3 = p.test(expected_revision=2)
    assert r3["verdict"] == "bypassed" and r3["through"]["usedProxy"] is False


@pytest.mark.parametrize(
    ("scenario", "status", "used_proxy"),
    [
        ("timeout_open", "timeout", False), ("tls_open", "tls_error", True),
        ("http_503", "http_error", True), ("redirect_302", "http_error", True),
        ("empty", "invalid_response", True), ("html", "invalid_response", True),
        ("no_ip", "invalid_response", True), ("bad_ip", "invalid_response", True),
        ("dup_key", "invalid_response", True), ("non_utf8", "invalid_response", True),
        ("ctrl", "invalid_response", True), ("oversized", "invalid_response", True),
    ],
)
def test_leg_error_categories_and_response_bounds(
    tmp_path, monkeypatch: pytest.MonkeyPatch, scenario: str, status: str, used_proxy: bool
) -> None:
    through_calls = 0

    def _https(leg: str) -> urllib.request.HTTPSHandler:
        def _handle(req: urllib.request.Request) -> Any:
            nonlocal through_calls
            if leg == "direct":
                return _resp(req.full_url, _body(PUB_DIRECT_V4, "US"))
            through_calls += 1
            if scenario == "timeout_open":
                raise TimeoutError("slow proxy")
            if scenario == "tls_open":
                raise ssl.SSLCertVerificationError("bad cert")
            if scenario == "http_503":
                return _resp(req.full_url, b"unavailable", status=503)
            if scenario == "redirect_302":
                return _resp(req.full_url, b"", status=302, hdrs={"Location": "https://redirect.example/evil"})
            bodies = {
                "empty": b"", "html": b"<html>captive</html>", "no_ip": b"fl=1\nloc=US\n",
                "bad_ip": b"ip=not-an-ip\n", "dup_key": f"ip={PUB_PROXY_V4}\nip={PUB_DIRECT_V4}\n".encode(),
                "non_utf8": b"\xff\xfe", "ctrl": f"ip={PUB_PROXY_V4}\x00\n".encode(),
                "oversized": f"ip={PUB_PROXY_V4}\n".encode() + b"a=1\n" * (MAX_RESPONSE_BYTES // 3),
            }
            return _resp(req.full_url, bodies[scenario])

        return _StubHTTPS(_handle)

    _patch(monkeypatch, _https)
    res = _proxy(tmp_path, custom=True).test(expected_revision=1)
    assert res["verdict"] == "failed" and res["through"]["status"] == status
    assert res["through"]["usedProxy"] is used_proxy and through_calls == 1
    assert "exitAddress" not in res["through"] and "location" not in res["through"]


@pytest.mark.parametrize("raw_loc", [None, "", "us", "USA", "T1"])
def test_invalid_or_missing_location_omitted(tmp_path, monkeypatch: pytest.MonkeyPatch, raw_loc: str | None) -> None:
    _patch(monkeypatch, lambda _l: _StubHTTPS(lambda r: _resp(r.full_url, _body(PUB_DIRECT_V4, raw_loc))))
    res = _proxy(tmp_path).test(expected_revision=0)
    assert res["verdict"] == "direct" and res["direct"]["exitAddress"] == PUB_DIRECT_V4 and "location" not in res["direct"]


def test_fixed_destination_no_credentials_no_caller_url_no_persistence(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[tuple[str, str, dict[str, str]]] = []
    _patch(
        monkeypatch,
        lambda _l: _StubHTTPS(
            lambda r: (
                captured.append((r.get_method(), r.full_url, {k.lower(): v for k, v in r.header_items()})),
                _resp(r.full_url, _body(PUB_DIRECT_V4, "US", extra="uag=raw-secret-header")),
            )[1]
        ),
    )
    home = secure_private_directory(tmp_path / "home", create=True)
    p = DaemonProxy(home, environ={}, system=lambda: {})
    unexpected: dict[str, Any] = {"url": "https://caller.example/"}
    with pytest.raises(TypeError):
        p.test(expected_revision=0, **unexpected)
    res = p.test(expected_revision=0)
    assert list(home.iterdir()) == [] and len(captured) == 1
    assert captured[0][0] == "GET" and captured[0][1] == PROBE_URL
    assert not ({"authorization", "proxy-authorization", "cookie"} & set(captured[0][2]))
    assert "raw-secret-header" not in json.dumps(res)


def test_validation_stale_revision_unavailable_policy_and_corrupt_store(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    snaps = 0
    _patch(monkeypatch, lambda _l: _StubHTTPS(lambda r: _resp(r.full_url, _body(PUB_DIRECT_V4, "US"))))
    home = secure_private_directory(tmp_path / "home", create=True)
    p = DaemonProxy(home, environ={}, system=lambda: {})
    orig = p.snapshot

    def _count(*, expected_revision: int | None = None):
        nonlocal snaps
        snaps += 1
        return orig(expected_revision=expected_revision)

    monkeypatch.setattr(p, "snapshot", _count)
    for bad in (-1, True, False, MAX_REVISION, "0", 1.5, None):
        with pytest.raises(ValueError):
            p.test(expected_revision=bad)
    assert snaps == 0
    p.test(expected_revision=0)
    assert snaps == 1
    p.set(expected_revision=0, mode="off", no_proxy=[])
    with pytest.raises(RevisionConflict) as conflict:
        p.test(expected_revision=0)
    assert conflict.value.current_revision == 1
    bad_env = DaemonProxy(home, environ={"HTTPS_PROXY": "socks5://proxy.example:1080"}, system=lambda: {})
    bad_env.set(expected_revision=1, mode="auto", no_proxy=[])
    with pytest.raises(ProxyUnavailableError) as unavail:
        bad_env.test(expected_revision=2)
    assert "proxy.example" not in str(unavail.value)
    state = home / "daemon-proxy.json"
    state.write_text("{corrupt", encoding="utf-8")
    state.chmod(0o600)
    with pytest.raises(StoreUnavailable):
        p.test(expected_revision=2)


def test_worker_setup_failure_releases_home(tmp_path, monkeypatch):
    def unavailable(**kwargs):
        raise RuntimeError("cannot start workers")

    service = _proxy(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(probe, "ThreadPoolExecutor", unavailable)
        with pytest.raises(RuntimeError, match="cannot start workers"):
            service.test(expected_revision=0)
    _patch(monkeypatch, lambda _: _StubHTTPS(lambda r: _resp(r.full_url, _body(PUB_DIRECT_V4))))
    assert service.test(expected_revision=0)["verdict"] == "direct"


def test_single_active_test_per_home_across_instances_without_locks(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    entered, release, block_first = threading.Event(), threading.Event(), True

    def _https(_leg: str) -> urllib.request.HTTPSHandler:
        def _handle(req: urllib.request.Request) -> Any:
            nonlocal block_first
            if block_first:
                block_first = False
                entered.set()
                release.wait(timeout=3.0)
            return _resp(req.full_url, _body(PUB_DIRECT_V4, "US"))

        return _StubHTTPS(_handle)

    _patch(monkeypatch, _https)
    h1 = secure_private_directory(tmp_path / "h1", create=True)
    h2 = secure_private_directory(tmp_path / "h2", create=True)
    p1, p1_dup, p2 = (
        DaemonProxy(h1, environ={}, system=lambda: {}),
        DaemonProxy(h1 / ".", environ={}, system=lambda: {}),
        DaemonProxy(h2, environ={}, system=lambda: {}),
    )
    out: dict[str, Any] = {}
    t = threading.Thread(target=lambda: out.update(res=p1.test(expected_revision=0)))
    t.start()
    try:
        assert entered.wait(timeout=2.0)
        for inst in (p1, p1_dup):
            with pytest.raises(ProxyUnavailableError):
                inst.test(expected_revision=0)
        assert p1_dup.set(expected_revision=0, mode="off", no_proxy=[])["revision"] == 1
        assert p2.test(expected_revision=0)["verdict"] == "direct"
    finally:
        release.set()
        t.join(timeout=3.0)
    assert out["res"]["revision"] == 0 and p1_dup.test(expected_revision=1)["verdict"] == "direct"


def test_stalled_resolver_keeps_home_claimed_and_prevents_late_dial(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    entered, release, dials = threading.Event(), threading.Event(), 0

    def _stalled(_host: str) -> tuple[str, ...]:
        entered.set()
        release.wait(timeout=3.0)
        return ()

    def _https(_leg: str) -> urllib.request.HTTPSHandler:
        def _handle(req: urllib.request.Request) -> Any:
            nonlocal dials
            dials += 1
            return _resp(req.full_url, _body(PUB_DIRECT_V4, "US"))

        return _StubHTTPS(_handle)

    _patch(monkeypatch, _https, resolver=_stalled, timeout=0.06)
    p = _proxy(tmp_path)
    t0 = time.monotonic()
    try:
        res = p.test(expected_revision=0)
        assert entered.is_set() and (time.monotonic() - t0) < 0.5
        assert res["verdict"] == "failed" and res["direct"]["status"] == "timeout"
        with pytest.raises(ProxyUnavailableError):
            p.test(expected_revision=0)
    finally:
        release.set()

    _patch(monkeypatch, _https, resolver=lambda _h: (), timeout=1.0)
    deadline, recovered = time.monotonic() + 2.0, None
    while time.monotonic() < deadline:
        try:
            recovered = p.test(expected_revision=0)
            break
        except ProxyUnavailableError:
            time.sleep(0.01)
    assert recovered is not None and recovered["verdict"] == "direct" and dials == 1


def test_concurrent_legs_and_blocking_response_close_do_not_block_caller(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    barrier = threading.Barrier(2, timeout=2.0)
    _patch(
        monkeypatch,
        lambda leg: _StubHTTPS(
            lambda r: (
                barrier.wait(),
                _resp(r.full_url, _body(PUB_DIRECT_V4 if leg == "direct" else PUB_PROXY_V4, "US")),
            )[1]
        ),
    )
    p = _proxy(tmp_path, custom=True)
    assert p.test(expected_revision=1)["verdict"] == "working"

    unblock_read, unblock_close, close_started = threading.Event(), threading.Event(), threading.Event()

    class _BlockingCloseBody:
        code, status, msg = 200, 200, "OK"

        def info(self) -> dict[str, str]:
            return {}

        def read(self, _size: int = -1) -> bytes:
            unblock_read.wait(timeout=3.0)
            return b""

        def close(self) -> None:
            close_started.set()
            unblock_close.wait(timeout=3.0)

    _patch(
        monkeypatch,
        lambda leg: _StubHTTPS(
            lambda r: _resp(r.full_url, _body(PUB_DIRECT_V4, "US")) if leg == "direct" else _BlockingCloseBody()
        ),
        timeout=0.06,
    )
    t0 = time.monotonic()
    try:
        res = p.test(expected_revision=1)
        assert (time.monotonic() - t0) < 0.5 and res["verdict"] == "failed"
        assert res["direct"]["status"] == "ok" and res["through"]["status"] == "timeout"
        assert close_started.wait(timeout=1.0)
    finally:
        unblock_read.set()
        unblock_close.set()


def test_default_https_handler_preserves_verified_tls_and_pinned_local_sni(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pinned: list[tuple[str, str, str | None, ssl.SSLContext]] = []

    def _capture(_route, connection, request, **kwargs):
        pinned.append((connection.__name__, request.host, request.get_header("Host"), kwargs["context"]))
        return _resp(request.full_url, _body(PUB_DIRECT_V4, "US"))

    monkeypatch.setattr(probe, "_local_addresses", lambda _h: (LOOPBACK_V4,))
    monkeypatch.setattr(DaemonProxyHandler, "do_open", _capture)
    assert _proxy(tmp_path).test(expected_revision=0)["verdict"] == "direct"
    assert len(pinned) == 1
    cls_name, host, host_hdr, ctx = pinned[0]
    assert cls_name == "_PinnedHTTPSConnection" and host == LOOPBACK_V4 and host_hdr == PROBE_HOST
    assert ctx.check_hostname is True and ctx.verify_mode == ssl.CERT_REQUIRED


def test_local_loopback_proxy_connect_502_no_retry_redacted(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[tuple[str, str]] = []

    class _ConnectReject(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return None

        def do_CONNECT(self) -> None:
            recorded.append(("CONNECT", self.path))
            self.send_response(502, "secret-upstream-banner")
            self.end_headers()

    server = ThreadingHTTPServer((LOOPBACK_V4, 0), _ConnectReject)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        phost, pport = server.server_address
        _patch(
            monkeypatch,
            lambda leg: _StubHTTPS(lambda r: _resp(r.full_url, _body(PUB_DIRECT_V4, "US")))
            if leg == "direct"
            else urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        )
        p = _proxy(tmp_path)
        p.set(expected_revision=0, mode="custom", endpoint=f"http://{phost}:{pport}", no_proxy=[])
        res = p.test(expected_revision=1)
        assert res["verdict"] == "failed" and res["direct"]["status"] == "ok"
        assert res["through"]["status"] == "network_error" and res["through"]["usedProxy"] is False
        assert recorded == [("CONNECT", f"{PROBE_HOST}:443")]
        assert "secret-upstream-banner" not in json.dumps(res) and str(pport) not in json.dumps(res)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)
