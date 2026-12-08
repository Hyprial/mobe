"""Display budget versus refresh budget, and the ALL_PROXY route.

Decisions recorded here instead of inline:

* KP-271 (b), replacing ``tests/shell/login/refresh/test_shortlink_budget.py``:
  with a 0.5 s display budget and a token endpoint answering after 1.0 s
  (the production 3 s / 6 s ratio), the caller gets ``SHORT_LINK_TIMEOUT``
  without waiting for the token, and the refresh still finishes in the
  daemon: the stored refresh ends equal to the issuer's current value.  No
  process exit is involved any more.
* ALL_PROXY (t1rd step 4 Q2, replacing
  ``tests/shell/login/oidc_merge/test_all_proxy_refresh.py``): the transport
  is the daemon assembly's ``issuer_transport(os.environ)`` on an
  ALL_PROXY-only environment, and discovery, the token request and the ``/j``
  POST all pass through the relay.  The derivation is asserted first so an
  empty proxy cannot pass.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from .support import (
    FIRST_REFRESH,
    REFRESH_PREFIX,
    SHORT,
    ForwardingProxy,
    JServer,
    MintingIssuer,
    assert_reason,
    clear_proxy_environment,
    local_refresh,
    seed_home,
    short_link,
)


def test_a_slow_token_answer_times_out_the_display_but_is_still_saved(
    tmp_path: Path,
) -> None:
    with MintingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_delay = 1.0
        started = time.monotonic()
        outcome = short_link(
            home, issuer=issuer.issuer, endpoint=j.endpoint, display_timeout=0.5
        )
        elapsed = time.monotonic() - started

        assert_reason(outcome, "SHORT_LINK_TIMEOUT")
        assert elapsed < 0.95
        deadline = time.monotonic() + 5.0
        while local_refresh(home) == FIRST_REFRESH and time.monotonic() < deadline:
            time.sleep(0.05)
        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == issuer.current == REFRESH_PREFIX + "1"
        assert issuer.state.family_revoked is False


def test_all_proxy_only_routes_discovery_token_and_short_link_through_the_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.core.app.configuration.network_profile import issuer_transport

    clear_proxy_environment(monkeypatch)
    with ForwardingProxy() as proxy, MintingIssuer() as issuer, JServer() as j:
        monkeypatch.setenv("ALL_PROXY", proxy.url)
        transport = issuer_transport(os.environ)
        assert transport.proxy == proxy.url
        home = seed_home(tmp_path, issuer.issuer)
        outcome = short_link(
            home, issuer=issuer.issuer, endpoint=j.endpoint, transport=transport
        )

        assert_reason(outcome, None, short=SHORT)
        seen = list(proxy.seen)
    assert f"GET {issuer.issuer}/.well-known/openid-configuration" in seen, seen
    assert f"POST {issuer.issuer}/api/token" in seen, seen
    assert f"POST {j.endpoint}" in seen, seen
