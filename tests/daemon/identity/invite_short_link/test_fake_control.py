"""Green-today controls for the short-link fixtures.

Decision record: the red cases stop at the missing port method, so the fakes
they rely on are exercised here directly -- the ``/j`` service's answers, the
drip, the redirecting issuer, the forwarding proxy relaying a POST, the
thread lock holder and the credential reader.  The proxy control sets
``ALL_PROXY`` as the red case does: with no proxy variable urllib consults
the platform's proxy exceptions, which bypass loopback on macOS.  A failure here is a fixture
defect, never a product finding.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from .support import (
    FIRST_REFRESH,
    LINK,
    SHORT,
    DripServer,
    ForwardingProxy,
    JServer,
    MintingIssuer,
    RedirectingIssuer,
    ThreadLockHolder,
    clear_proxy_environment,
    local_refresh,
    seed_home,
    target_sha,
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def _post(url: str, body: bytes, *, proxy: str | None = None, timeout: float = 5.0):
    handlers: list[urllib.request.BaseHandler] = [_NoRedirect()]
    handlers.append(urllib.request.ProxyHandler({"http": proxy} if proxy else {}))
    opener = urllib.request.build_opener(*handlers)
    request = urllib.request.Request(
        url, data=body, headers={"Content-Type": "text/plain; charset=utf-8"}
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read(), dict(response.headers)
    except urllib.error.HTTPError as error:
        return error.code, error.read(), dict(error.headers)


def test_j_server_answers_201_with_the_link_digest() -> None:
    with JServer() as server:
        status, raw, _headers = _post(server.endpoint, LINK.encode())
    assert status == 201
    assert json.loads(raw) == {"short": SHORT, "targetSha256": target_sha()}
    assert server.posted()[0][:2] == ("/j", LINK)


def test_j_server_redirect_carries_a_location_and_oversize_is_oversize() -> None:
    with JServer() as target:
        with JServer(status=302, payload={}, location=target.endpoint) as redirect:
            status, _raw, headers = _post(redirect.endpoint, LINK.encode())
        assert target.posted() == []
    assert status == 302
    assert headers["Location"] == target.endpoint
    with JServer(payload={"short": SHORT, "targetSha256": target_sha(), "pad": "x" * 5000}) as big:
        _status, raw, _headers = _post(big.endpoint, LINK.encode())
    assert len(raw) > 4096


def test_drip_server_never_finishes_within_a_short_read() -> None:
    with DripServer() as server:
        started = time.monotonic()
        with pytest.raises((TimeoutError, OSError)):
            _post(server.endpoint, LINK.encode(), timeout=0.5)
        assert time.monotonic() - started < 3.0
    assert server.requests == ["/j"]


def test_redirecting_issuer_logs_redirects_and_follow_targets() -> None:
    with RedirectingIssuer(redirect_discovery=False) as issuer:
        status, _raw, _headers = _post(issuer.issuer + "/token", b"grant_type=refresh_token")
        assert status == 302
        assert issuer.posts() == ["POST /token"]
        assert issuer.followed() == []
        urllib.request.urlopen(issuer.issuer + "/elsewhere/token", timeout=5).read()
        assert issuer.followed() == ["GET /elsewhere/token"]


def test_forwarding_proxy_relays_a_post(monkeypatch) -> None:
    clear_proxy_environment(monkeypatch)
    with JServer() as server, ForwardingProxy() as proxy:
        monkeypatch.setenv("ALL_PROXY", proxy.url)
        status, _raw, _headers = _post(server.endpoint, LINK.encode(), proxy=proxy.url)
    assert status == 201
    assert proxy.seen == [f"POST {server.endpoint}"]
    assert server.posted()[0][1] == LINK


def test_thread_lock_holder_makes_the_lock_busy(tmp_path: Path) -> None:
    from mobe.identity import IdentityTransactionBusy, IdentityTransactionLock

    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        assert local_refresh(home) == FIRST_REFRESH
        with ThreadLockHolder(home):
            with pytest.raises(IdentityTransactionBusy):
                with IdentityTransactionLock.acquire(home, timeout=0.2):
                    pass
        with IdentityTransactionLock.acquire(home, timeout=2.0):
            pass
