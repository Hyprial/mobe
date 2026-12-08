"""An ALL_PROXY-only shell routes the CLI refresh through the proxy (step 4, Q2).

Decision record (t1rd 2026-12-08, Q2): this case replaces the coverage of
``tests/shell/login/device/test_boundaries.py::
test_all_proxy_only_shell_routes_the_whole_login_through_the_proxy``, which
goes away with the CLI-side client.  The proxy is set only in the process
environment, not in the ``environ`` handed to ``refresh_access_token``: the
transport's proxy is derived from ``os.environ`` at the CLI assembly point.
It is green before the merge (the old client derives the proxy) and must stay
green after it; it is the control beside the daemon-side red cases.
"""

from __future__ import annotations

import urllib.request
from pathlib import Path

from tests.fixtures.network.fake_oidc import fake_oidc

from mobe.core.app.login.flow import refresh_access_token

from .support import (
    ForwardingProxy,
    clear_proxy_environment,
    make_home,
    profile_for,
    seed_credential,
)


def test_all_proxy_only_cli_refresh_routes_discovery_and_token_through_the_proxy(
    tmp_path: Path, monkeypatch
) -> None:
    clear_proxy_environment(monkeypatch)
    monkeypatch.setattr(urllib.request, "_opener", None)
    home = make_home(tmp_path)
    with ForwardingProxy() as proxy:
        monkeypatch.setenv("ALL_PROXY", proxy.url)
        with fake_oidc() as server:
            seed_credential(home, server.issuer, refresh_token="fake-refresh-token-1")
            access = refresh_access_token(
                profile_for(server.issuer, client_id="fake-client-id"),
                environ={"MOBE_HOME": str(home), "MOBE_OWNER": ""},
                mobe_home=home,
            )
    assert access == "fake-access-token-1"
    assert any(
        line.startswith("GET ") and line.endswith("/.well-known/openid-configuration")
        for line in proxy.seen
    ), proxy.seen
    token_posts = [
        line for line in proxy.seen if line.startswith("POST ") and line.endswith("/api/token")
    ]
    assert len(token_posts) == 1, proxy.seen
