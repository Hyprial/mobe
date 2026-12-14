"""Redirect-refusing, origin-pinned HTTP transport for BetterAuth mailbox calls.

Decisions recorded here instead of inline:

* Reuses ``_RefuseRedirect`` from ``oidc.py`` so every 3xx response stops
  before a second HTTP request can ever be sent (neither cross-origin nor
  same-origin redirects are followed, and auth headers never leave the bound
  issuer origin).
* Every target URL is built strictly from the bound ``issuer`` base plus the
  wire contract's relative path/query, and its parsed origin is verified equal
  to ``_origin(issuer)`` before opening the connection.
* ``HttpTransport`` is required from the composition root; this client never
  reads proxy environment variables or constructs a default transport.
* Response bodies are size-capped and exceptions never include headers, tokens,
  capabilities, request bodies, or upstream response text.
"""

from __future__ import annotations

import http.client
import json
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from ...home_binding import normalize_issuer
from ....interface import MailboxHttpRequest, MailboxUnavailable
from ...ports import HttpTransport
from ..oidc import USER_AGENT, _RefuseRedirect, _origin

_MAX_RESPONSE_BYTES = 1024 * 1024
_MIN_SOCKET_TIMEOUT_S = 0.01


def _build_bound_url(issuer: str, request: MailboxHttpRequest) -> str:
    base = normalize_issuer(issuer)
    base_origin = _origin(base)
    if base_origin is None:
        raise MailboxUnavailable("invalid-issuer-url")
    path = request.path
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        raise MailboxUnavailable("invalid-request-path")
    if "://" in path or any(ord(ch) < 0x20 for ch in path):
        raise MailboxUnavailable("invalid-request-path")
    url = base + path
    if request.query:
        encoded_query = urllib.parse.urlencode(list(request.query))
        if encoded_query:
            url = f"{url}?{encoded_query}"
    if _origin(url) != base_origin:
        raise MailboxUnavailable("origin-mismatch")
    return url


def _read_bounded(stream: Any, status: int) -> bytes:
    try:
        data = stream.read(_MAX_RESPONSE_BYTES + 1)
    except TimeoutError:
        raise MailboxUnavailable("timeout", status_code=status) from None
    except http.client.HTTPException:
        raise MailboxUnavailable("http-malformed", status_code=status) from None
    except OSError:
        raise MailboxUnavailable("network-unreachable", status_code=status) from None
    if len(data) > _MAX_RESPONSE_BYTES:
        raise MailboxUnavailable("response-too-large", status_code=status)
    return data


def _decode_json(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


class MailboxHttpClient:
    """Single-hop, origin-pinned HTTP client owned by the credential boundary."""

    def __init__(self, transport: HttpTransport) -> None:
        if not isinstance(transport, HttpTransport):
            raise TypeError("transport must be an HttpTransport")
        self._transport = transport
        self._opener = (
            None
            if transport.proxy_handler_factory is not None
            else transport.build_opener(_RefuseRedirect())
        )

    def _request_opener(self) -> urllib.request.OpenerDirector:
        if self._opener is not None:
            return self._opener
        return self._transport.build_opener(_RefuseRedirect())

    def send_json(
        self,
        *,
        issuer: str,
        request: MailboxHttpRequest,
        auth_header: tuple[str, str],
        timeout: float,
    ) -> tuple[int, Any, dict[str, str]]:
        """Execute one bounded single-hop JSON request against ``issuer``."""

        if timeout <= 0:
            raise MailboxUnavailable("timeout")
        url = _build_bound_url(issuer, request)
        headers: dict[str, str] = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        for key, value in request.extra_headers:
            headers[key] = value
        auth_name, auth_value = auth_header
        headers[auth_name] = auth_value
        body: bytes | None = None
        if request.json_body is not None:
            body = json.dumps(
                dict(request.json_body), sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
            headers["Content-Type"] = "application/json"

        wire_request = urllib.request.Request(
            url,
            data=body,
            headers=headers,
            method=request.method,
        )
        socket_timeout = max(_MIN_SOCKET_TIMEOUT_S, timeout)
        try:
            opener = self._request_opener()
            with opener.open(wire_request, timeout=socket_timeout) as response:
                status = int(response.status)
                resp_headers = {k.lower(): v for k, v in response.headers.items()}
                raw = _read_bounded(response, status)
        except urllib.error.HTTPError as error:
            try:
                status = int(error.code)
                if 300 <= status < 400:
                    raise MailboxUnavailable("redirect-refused", status_code=status) from None
                resp_headers = {k.lower(): v for k, v in error.headers.items()}
                raw = _read_bounded(error, status)
            finally:
                error.close()
        except TimeoutError:
            raise MailboxUnavailable("timeout") from None
        except urllib.error.URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise MailboxUnavailable("timeout") from None
            raise MailboxUnavailable("network-unreachable") from None
        except http.client.HTTPException:
            raise MailboxUnavailable("http-malformed") from None
        except OSError:
            raise MailboxUnavailable("network-unreachable") from None

        return status, _decode_json(raw), resp_headers


__all__ = ["MailboxHttpClient"]
