"""Route HTTP and HTTPS requests with one immutable daemon proxy snapshot.

The handler replaces urllib's ambient proxy and both default protocol handlers.
It selects the connection class itself on each request, including redirects.
Pass a custom TLS context directly to this handler. The opener still owns
request preparation, HTTP status processing and redirect policy.

Failures are redacted to fixed words.  ``DaemonProxyTransportError.not_connected``
keeps the one fact a caller cannot recover from them: every connection attempt
was refused or its name was not found, so nothing of the request was sent.
Only a ``URLError`` can say so: urllib wraps the connecting and sending phase in
one, while a failure to read the answer arrives bare.  A request with a body
goes to the next local address only after such a failure, because the first
address may already have acted on it.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from mobe.core.runtime.ports import HttpTransportError

from .policy import _is_loopback, _is_unspecified, _normalize_proxy_url, _parse_host_or_ip

__all__ = [
    "DaemonProxyHandler",
    "DaemonProxyTransportError",
    "HostResolver",
    "ProxySnapshotLike",
    "proxy_handler",
]

type IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
type HostResolver = Callable[[str], Iterable[str | IPAddress] | None]

class ProxySnapshotLike(Protocol):
    """Duck-typed proxy policy view supplied by ``daemon_proxy.policy``."""

    @property
    def value(self) -> str | None: ...

    def bypasses(self, host: str) -> bool: ...


class DaemonProxyTransportError(HttpTransportError):
    """Redacted transport failure carrying a fixed category and safe message."""

    def __init__(self, category: str, message: str, *, not_connected: bool = False) -> None:
        self.category = category
        self.not_connected = not_connected
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class _Destination:
    scheme: str
    host: str
    port: int | None
    ip: IPAddress | None
    is_loopback: bool
    is_local_name: bool


def _is_deprecated_compatible_ipv6(addr: IPAddress) -> bool:
    if not isinstance(addr, ipaddress.IPv6Address):
        return False
    if addr.is_unspecified or addr.is_loopback or addr.ipv4_mapped is not None:
        return False
    return (int(addr) >> 32) == 0


def _format_hostport(host: str, port: int | None) -> str:
    formatted_host = f"[{host}]" if ":" in host else host
    return formatted_host if port is None else f"{formatted_host}:{port}"


def _parse_proxy_setting(value: object) -> tuple[str, str | None]:
    if value is None:
        return "unavailable", None
    if value == "direct":
        return "direct", None
    try:
        endpoint = _normalize_proxy_url(value, require_port=True)
    except ValueError:
        return "invalid", None
    return "proxy", urllib.parse.urlsplit(endpoint).netloc


def _parse_destination(url: str) -> _Destination:
    try:
        if not isinstance(url, str) or any(ord(c) < 32 or ord(c) == 127 for c in url):
            raise ValueError
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https"):
            raise ValueError
        host, port = _parse_host_or_ip(
            parsed.netloc, allow_brackets=True, allow_unbracketed_ipv6=False,
            allow_port=True, message="invalid destination",
        )
    except ValueError:
        raise DaemonProxyTransportError("destination_invalid", "destination URL is invalid") from None
    if isinstance(host, str):
        local = host == "localhost" or host.endswith(".localhost")
        return _Destination(parsed.scheme, host, port, None, local, local)
    if _is_deprecated_compatible_ipv6(host):
        raise DaemonProxyTransportError("destination_ambiguous", "ambiguous destination address")
    return _Destination(parsed.scheme, str(host), port, host, _is_loopback(host), False)


def _parse_resolved_ip(item: str | IPAddress) -> IPAddress:
    try:
        addr = item if isinstance(item, (ipaddress.IPv4Address, ipaddress.IPv6Address)) else ipaddress.ip_address(item)
    except (TypeError, ValueError):
        raise DaemonProxyTransportError(
            "destination_invalid", "destination resolution returned an invalid address"
        ) from None
    if _is_unspecified(addr):
        raise DaemonProxyTransportError(
            "destination_unspecified", "destination address is unspecified"
        )
    if _is_deprecated_compatible_ipv6(addr):
        raise DaemonProxyTransportError(
            "destination_ambiguous", "destination address spelling is ambiguous"
        )
    return addr


def _is_ssl_error(exc: BaseException) -> bool:
    if isinstance(exc, ssl.SSLError):
        return True
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, ssl.SSLError):
        return True
    return False


def _is_timeout_error(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, TimeoutError):
        return True
    return False


def _redact_transport_error(exc: BaseException, *, proxied: bool) -> DaemonProxyTransportError:
    if _is_ssl_error(exc):
        return DaemonProxyTransportError("tls_failed", "TLS verification failed")
    if _is_timeout_error(exc):
        if proxied:
            return DaemonProxyTransportError("proxy_timeout", "proxy request timed out")
        return DaemonProxyTransportError("direct_timeout", "direct request timed out")
    not_connected = isinstance(exc, urllib.error.URLError) and isinstance(
        exc.reason, (ConnectionRefusedError, socket.gaierror)
    )
    if proxied:
        return DaemonProxyTransportError("proxy_failed", "proxy transport failed", not_connected=not_connected)
    return DaemonProxyTransportError("direct_failed", "direct transport failed", not_connected=not_connected)


def _pinned_https_connection(server_hostname: str) -> type[http.client.HTTPSConnection]:
    class _PinnedHTTPSConnection(http.client.HTTPSConnection):
        def connect(self) -> None:
            http.client.HTTPConnection.connect(self)
            self.sock = self._context.wrap_socket(self.sock, server_hostname=server_hostname)

    return _PinnedHTTPSConnection


class DaemonProxyHandler(
    urllib.request.ProxyHandler, urllib.request.HTTPHandler, urllib.request.HTTPSHandler
):
    """Per-request routing handler driven by a daemon proxy snapshot."""

    handler_order = 100

    def __init__(
        self,
        snapshot: ProxySnapshotLike,
        *,
        resolver: HostResolver | None = None,
        context: ssl.SSLContext | None = None,
    ) -> None:
        urllib.request.HTTPSHandler.__init__(self, context=context)
        self.proxies: dict[str, str] = {}
        self._snapshot = snapshot
        self._resolver = resolver
        self._mode, self._proxy_hostport = _parse_proxy_setting(snapshot.value)

    def http_open(self, req: urllib.request.Request) -> Any:
        return self._open_with_policy(req, "http")

    def https_open(self, req: urllib.request.Request) -> Any:
        return self._open_with_policy(req, "https")

    def _resolve_local_loopbacks(self, dest: _Destination) -> tuple[IPAddress, ...]:
        if dest.ip is not None or self._resolver is None:
            return ()
        try:
            raw_answers = self._resolver(dest.host)
        except OSError:
            return ()
        if not raw_answers:
            return ()
        loopbacks: list[IPAddress] = []
        remotes: list[IPAddress] = []
        for entry in raw_answers:
            addr = _parse_resolved_ip(entry)
            if _is_loopback(addr):
                loopbacks.append(addr)
            else:
                remotes.append(addr)
        if dest.is_local_name and remotes:
            raise DaemonProxyTransportError(
                "destination_misdirected", "local destination resolved outside loopback"
            )
        if loopbacks and remotes:
            raise DaemonProxyTransportError(
                "destination_mixed", "destination resolved to mixed local and remote addresses"
            )
        return tuple(loopbacks) if loopbacks else ()

    def _should_bypass_remote(self, host: str) -> bool:
        try:
            return bool(self._snapshot.bypasses(host))
        except (TypeError, ValueError):
            raise DaemonProxyTransportError(
                "destination_invalid", "destination host is not allowed"
            ) from None

    def _send(
        self,
        req: urllib.request.Request,
        *,
        proxied: bool,
        pinned_sni: str | None = None,
    ) -> Any:
        try:
            if req.type == "https":
                connection = (
                    _pinned_https_connection(pinned_sni)
                    if pinned_sni is not None
                    else http.client.HTTPSConnection
                )
                response = self.do_open(connection, req, context=self._context)
            else:
                response = self.do_open(http.client.HTTPConnection, req)
            if response is None:
                raise http.client.RemoteDisconnected()
            return response
        except (http.client.HTTPException, OSError) as exc:
            failure = _redact_transport_error(exc, proxied=proxied)
        raise failure

    def _open_with_policy(self, req: urllib.request.Request, protocol: str) -> Any:
        if self._mode == "unavailable":
            raise DaemonProxyTransportError("proxy_unavailable", "daemon proxy is unavailable")
        if self._mode == "invalid":
            raise DaemonProxyTransportError(
                "proxy_invalid", "daemon proxy configuration is invalid"
            )

        if req.has_proxy() or req._tunnel_host is not None:
            req._tunnel_host = None
            req.full_url = req.full_url

        dest = _parse_destination(req.full_url)
        if dest.scheme != protocol:
            raise DaemonProxyTransportError("destination_invalid", "destination URL is invalid")

        pinned_loopbacks = self._resolve_local_loopbacks(dest)
        is_loopback = dest.is_loopback or bool(pinned_loopbacks)

        if pinned_loopbacks:
            if not req.has_header("Host"):
                req.add_unredirected_header("Host", _format_hostport(dest.host, dest.port))
            last_error: DaemonProxyTransportError | None = None
            not_connected = True
            for pinned_ip in pinned_loopbacks:
                connect_ip = (
                    pinned_ip.ipv4_mapped
                    if isinstance(pinned_ip, ipaddress.IPv6Address) and pinned_ip.ipv4_mapped is not None
                    else pinned_ip
                )
                req.host = _format_hostport(str(connect_ip), dest.port)
                try:
                    return self._send(
                        req,
                        proxied=False,
                        pinned_sni=dest.host if protocol == "https" else None,
                    )
                except DaemonProxyTransportError as err:
                    last_error = err
                    not_connected = not_connected and err.not_connected
                    if req.data is not None and not err.not_connected:
                        break
            assert last_error is not None
            last_error.not_connected = not_connected
            raise last_error

        if is_loopback:
            if dest.is_local_name:
                if not req.has_header("Host"):
                    req.add_unredirected_header("Host", _format_hostport(dest.host, dest.port))
                req.host = _format_hostport(dest.host, dest.port)
            return self._send(req, proxied=False)

        if self._mode == "direct" or self._should_bypass_remote(dest.host):
            return self._send(req, proxied=False)

        assert self._proxy_hostport is not None
        req.set_proxy(self._proxy_hostport, "http")
        return self._send(req, proxied=True)


def proxy_handler(
    snapshot: ProxySnapshotLike,
    *,
    resolver: HostResolver | None = None,
    context: ssl.SSLContext | None = None,
) -> DaemonProxyHandler:
    """Create a stdlib urllib handler enforcing ``snapshot`` without ambient env lookup."""
    return DaemonProxyHandler(snapshot, resolver=resolver, context=context)
