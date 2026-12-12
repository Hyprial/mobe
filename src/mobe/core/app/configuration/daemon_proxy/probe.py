# Decision record (N7 daemon proxy link test, 2026-12-12):
# - Probe only the fixed public Cloudflare HTTPS trace endpoint with redirects
#   refused, no credentials, no retries, and a bounded body discarded after
#   extracting public exitAddress and 2-letter loc.
# - Keep the active home claimed via a per-run lease until all submitted legs
#   drain, prevent late dials past the deadline with a pre-HTTPS gate while
#   preserving plain HTTPSHandler for verified TLS and pinned local SNI, and
#   never block the caller on executor shutdown or response handle close.
# - Verify proxy transport from request-specific CONNECT req._tunnel_host
#   after the attempted request (Python HTTPS Request.set_proxy leaves
#   has_proxy() False); direct control success never masks proxy failure.
"""Bounded link test probe for daemon proxy verification."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
import http.client
import ipaddress
import os
from pathlib import Path
import re
import ssl
import threading
import time
from typing import Any
import urllib.error
import urllib.request

from .policy import ProxySnapshot, ProxyUnavailableError, _snapshot_is_unavailable
from .store import MAX_REVISION
from .transport import DaemonProxyHandler, DaemonProxyTransportError, _parse_proxy_setting

__all__ = [
    "MAX_ELAPSED_MS",
    "MAX_RESPONSE_BYTES",
    "PROBE_HOST",
    "PROBE_TIMEOUT_SECONDS",
    "PROBE_URL",
    "run_link_test",
    "validate_expected_revision",
]

PROBE_HOST = "www.cloudflare.com"
PROBE_URL = f"https://{PROBE_HOST}/cdn-cgi/trace"
PROBE_TIMEOUT_SECONDS = 5.0
MAX_ELAPSED_MS = 5000
MAX_RESPONSE_BYTES = 8192

_READ_CHUNK_BYTES = 2048
_EXPECTED_TUNNEL_HOSTS = frozenset({PROBE_HOST, f"{PROBE_HOST}:443"})
_TRACE_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_LOCATION_RE = re.compile(r"^[A-Z]{2}$")
_ACTIVE_HOMES_LOCK = threading.Lock()
_ACTIVE_HOMES: set[str] = set()
_clock: Callable[[], float] = time.monotonic


def _handler_for_snapshot(snapshot: ProxySnapshot) -> DaemonProxyHandler:
    from . import handler_for_snapshot

    return handler_for_snapshot(snapshot)


def _build_https_handler(_leg: str) -> urllib.request.HTTPSHandler:
    return urllib.request.HTTPSHandler(context=ssl.create_default_context())


class _RefuseRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        return None


class _DeadlineGateHandler(urllib.request.BaseHandler):
    handler_order = 200

    def __init__(self, deadline: float, cancel: threading.Event, clock: Callable[[], float]) -> None:
        self._deadline, self._cancel, self._clock = deadline, cancel, clock

    def https_open(self, req: urllib.request.Request) -> None:
        remaining = self._deadline - self._clock()
        if self._cancel.is_set() or remaining <= 0:
            raise TimeoutError("probe deadline exceeded")
        req.timeout = remaining
        return None


class _HandleTracker:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._handles: dict[int, Any] = {}
        self._closed = False

    def register(self, handle: Any) -> None:
        with self._lock:
            closed = self._closed
            if not closed:
                self._handles[id(handle)] = handle
        if closed:
            _safe_close(handle)

    def unregister(self, handle: Any) -> None:
        with self._lock:
            self._handles.pop(id(handle), None)

    def close_all_async(self) -> None:
        with self._lock:
            self._closed = True
            handles = list(self._handles.values())
            self._handles.clear()
        if handles:
            threading.Thread(
                target=lambda: [_safe_close(h) for h in handles],
                name="daemon-proxy-probe-close",
                daemon=True,
            ).start()


class _HomeLease:
    def __init__(self, home_key: str) -> None:
        self._home_key, self._pending = home_key, 1

    def add_worker(self) -> None:
        with _ACTIVE_HOMES_LOCK:
            self._pending += 1

    def release(self, _future: object = None) -> None:
        with _ACTIVE_HOMES_LOCK:
            self._pending -= 1
            if self._pending == 0:
                _ACTIVE_HOMES.discard(self._home_key)


def _safe_close(handle: Any) -> None:
    close = getattr(handle, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def validate_expected_revision(expected_revision: object) -> int:
    """Validate that ``expected_revision`` is a nonnegative safe integer."""
    if type(expected_revision) is not int or not (0 <= expected_revision < MAX_REVISION):
        raise ValueError("invalid expected revision")
    return expected_revision


def _resolve_route(snapshot: ProxySnapshot) -> str:
    if _snapshot_is_unavailable(snapshot.source, snapshot.value):
        raise ProxyUnavailableError("daemon proxy route is unavailable")
    if snapshot.source == "direct":
        return "direct"
    if _parse_proxy_setting(snapshot.value)[0] != "proxy":
        raise ProxyUnavailableError("daemon proxy route is unavailable")
    return "proxy"


def _make_leg(
    status: str,
    elapsed: float,
    *,
    used_proxy: bool,
    exit_address: str | None = None,
    location: str | None = None,
) -> dict[str, Any]:
    leg: dict[str, Any] = {
        "status": status,
        "elapsedMs": max(0, min(MAX_ELAPSED_MS, int(elapsed * 1000))),
        "usedProxy": bool(used_proxy),
    }
    if status == "ok":
        if exit_address is not None:
            leg["exitAddress"] = exit_address
        if location is not None:
            leg["location"] = location
    return leg


def _parse_trace_body(raw: bytes) -> tuple[str | None, str | None] | None:
    if not raw or len(raw) > MAX_RESPONSE_BYTES:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if any((ord(ch) < 0x20 and ch not in ("\r", "\n")) or ord(ch) == 0x7F for ch in text):
        return None
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if not line:
            continue
        key, sep, value = line.partition("=")
        if not sep or not _TRACE_KEY_RE.fullmatch(key) or key in fields:
            return None
        fields[key] = value
    raw_ip = fields.get("ip")
    if not raw_ip or "%" in raw_ip or not raw_ip.isascii() or raw_ip != raw_ip.strip():
        return None
    try:
        addr = ipaddress.ip_address(raw_ip)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv4Address) and str(addr) != raw_ip:
        return None
    is_public = (
        not (isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None)
        and addr.is_global
        and not (
            addr.is_private or addr.is_loopback or addr.is_link_local
            or addr.is_multicast or addr.is_reserved or addr.is_unspecified
        )
    )
    raw_loc = fields.get("loc")
    loc = raw_loc if raw_loc is not None and _LOCATION_RE.fullmatch(raw_loc) else None
    return (str(addr) if is_public else None), loc


def _compute_verdict(route: str, direct: dict[str, Any], through: dict[str, Any] | None) -> str:
    if route == "direct":
        return "direct" if direct["status"] == "ok" else "failed"
    assert through is not None
    if through["status"] != "ok":
        return "failed"
    if not through["usedProxy"]:
        return "bypassed"
    dip, tip = direct.get("exitAddress"), through.get("exitAddress")
    return "same_exit" if direct["status"] == "ok" and dip is not None and dip == tip else "working"


def _classify_error(exc: BaseException, *, used_proxy: bool, cancel: threading.Event) -> tuple[str, bool]:
    if isinstance(exc, urllib.error.HTTPError):
        _safe_close(exc)
        return "http_error", used_proxy
    if isinstance(exc, DaemonProxyTransportError):
        if exc.category in ("proxy_unavailable", "proxy_invalid"):
            raise ProxyUnavailableError("daemon proxy route is unavailable") from None
        if exc.category in ("proxy_timeout", "direct_timeout"):
            return "timeout", False
        if exc.category == "tls_failed":
            return "tls_error", used_proxy
        return ("timeout" if cancel.is_set() else "network_error"), False
    if isinstance(exc, ssl.SSLError):
        return "tls_error", used_proxy
    if isinstance(exc, TimeoutError):
        return "timeout", False
    if isinstance(exc, urllib.error.URLError):
        if isinstance(exc.reason, ssl.SSLError):
            return "tls_error", used_proxy
        if isinstance(exc.reason, TimeoutError):
            return "timeout", False
    if isinstance(exc, ValueError):
        return ("timeout", False) if cancel.is_set() else ("invalid_response", used_proxy)
    return ("timeout" if cancel.is_set() else "network_error"), False


def _read_bounded_body(
    resp: Any, *, deadline: float, cancel: threading.Event, clock: Callable[[], float]
) -> tuple[str, bytes]:
    if cancel.is_set() or clock() >= deadline:
        return "timeout", b""
    status_code = getattr(resp, "status", None)
    if status_code is None and hasattr(resp, "getcode"):
        status_code = resp.getcode()
    if status_code != 200:
        return "http_error", b""
    chunks: list[bytes] = []
    total = 0
    while total <= MAX_RESPONSE_BYTES:
        if cancel.is_set() or clock() >= deadline:
            return "timeout", b""
        chunk = resp.read(min(_READ_CHUNK_BYTES, MAX_RESPONSE_BYTES + 1 - total))
        if not chunk:
            break
        if not isinstance(chunk, (bytes, bytearray)):
            return "invalid_response", b""
        chunks.append(bytes(chunk))
        total += len(chunk)
    return ("invalid_response", b"") if total > MAX_RESPONSE_BYTES else ("ok", b"".join(chunks))


def _execute_leg(
    *, leg: str, snapshot: ProxySnapshot, deadline: float,
    cancel: threading.Event, tracker: _HandleTracker, clock: Callable[[], float],
) -> dict[str, Any]:
    leg_start = clock()
    remaining = deadline - leg_start
    if cancel.is_set() or remaining <= 0:
        return _make_leg("timeout", 0.0, used_proxy=False)
    opener = urllib.request.build_opener(
        _RefuseRedirectHandler(),
        _handler_for_snapshot(snapshot),
        _DeadlineGateHandler(deadline, cancel, clock),
        _build_https_handler(leg),
    )
    req = urllib.request.Request(
        PROBE_URL,
        headers={"Accept": "text/plain", "Cache-Control": "no-store", "Connection": "close"},
        method="GET",
    )
    used_proxy, resp = False, None
    try:
        resp = opener.open(req, timeout=remaining)
        used_proxy = leg != "direct" and req._tunnel_host in _EXPECTED_TUNNEL_HOSTS
        tracker.register(resp)
        read_status, raw_body = _read_bounded_body(resp, deadline=deadline, cancel=cancel, clock=clock)
    except (urllib.error.URLError, ssl.SSLError, TimeoutError, ValueError, http.client.HTTPException, OSError) as exc:
        observed_tunnel = leg != "direct" and req._tunnel_host in _EXPECTED_TUNNEL_HOSTS
        status, observed = _classify_error(exc, used_proxy=observed_tunnel, cancel=cancel)
        return _make_leg(status, clock() - leg_start, used_proxy=observed)
    finally:
        if resp is not None:
            tracker.unregister(resp)
            _safe_close(resp)
    if read_status != "ok":
        return _make_leg(
            read_status, clock() - leg_start, used_proxy=(False if read_status == "timeout" else used_proxy)
        )
    parsed = _parse_trace_body(raw_body)
    if parsed is None:
        return _make_leg("invalid_response", clock() - leg_start, used_proxy=used_proxy)
    return _make_leg("ok", clock() - leg_start, used_proxy=used_proxy, exit_address=parsed[0], location=parsed[1])


def run_link_test(home: Path, *, revision: int, snapshot: ProxySnapshot) -> dict[str, Any]:
    """Run one bounded link test for ``home`` against the fixed trace endpoint."""
    validate_expected_revision(revision)
    route = _resolve_route(snapshot)
    home_key = os.path.realpath(os.path.abspath(os.fspath(home)))
    with _ACTIVE_HOMES_LOCK:
        if home_key in _ACTIVE_HOMES:
            raise ProxyUnavailableError("daemon proxy test is already in progress")
        _ACTIVE_HOMES.add(home_key)
    lease, cancel, tracker = _HomeLease(home_key), threading.Event(), _HandleTracker()
    executor = ThreadPoolExecutor(max_workers=2 if route == "proxy" else 1, thread_name_prefix="daemon-proxy-probe")
    try:
        clock = _clock
        start = clock()
        deadline = start + max(0.0, min(5.0, float(PROBE_TIMEOUT_SECONDS)))
        direct_snap = (
            snapshot if route == "direct" else ProxySnapshot(source="direct", value="direct", no_proxy=snapshot.no_proxy)
        )
        leg_specs = [("direct", direct_snap)] + ([("through", snapshot)] if route == "proxy" else [])
        futures: dict[str, Future[dict[str, Any]]] = {}
        for name, leg_snapshot in leg_specs:
            lease.add_worker()
            try:
                fut = executor.submit(
                    _execute_leg,
                    leg=name, snapshot=leg_snapshot, deadline=deadline,
                    cancel=cancel, tracker=tracker, clock=clock,
                )
            except Exception:
                lease.release()
                raise
            fut.add_done_callback(lease.release)
            futures[name] = fut
        _, not_done = wait(tuple(futures.values()), timeout=max(0.0, deadline - clock()))
        if not_done:
            cancel.set()
            tracker.close_all_async()
            for fut in not_done:
                fut.cancel()
        results = {
            name: (_make_leg("timeout", clock() - start, used_proxy=False) if fut in not_done else fut.result(timeout=0))
            for name, fut in futures.items()
        }
        direct_res, through_res = results["direct"], results.get("through")
        output: dict[str, Any] = {
            "revision": revision, "route": route, "direct": direct_res,
            "verdict": _compute_verdict(route, direct_res, through_res),
        }
        if through_res is not None:
            output["through"] = through_res
        return output
    finally:
        cancel.set()
        tracker.close_all_async()
        executor.shutdown(wait=False, cancel_futures=True)
        lease.release()
