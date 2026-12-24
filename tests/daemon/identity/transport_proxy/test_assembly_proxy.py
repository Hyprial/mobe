"""Exercise Auto policy at the three daemon issuer assembly points.

On an ALL_PROXY-only host a synthetic remote issuer must use the relay.
Inspect the actual HTTP connection target, including after promotion.
A caller-supplied transport remains independent of the daemon setting.
"""

from __future__ import annotations

import http.client
import os
from pathlib import Path
import socket
import urllib.error

import pytest

from mobe.kernel import manysys
from tests.daemon.onboarding.issuer_proxy.support import (
    REMOTE_ISSUER,
    RecordingHttpProxy,
    SyntheticIssuerResponder,
)
from tests.fixtures.network.fake_oidc import fake_oidc

from .support import (
    AssemblyApp,
    ForwardingProxy,
    OwnerlessHome,
    RecordingGateway,
    clear_proxy_environment,
    promoted_inputs,
    seed_login,
)

PROXY_URL = "http://127.0.0.1:9"


def _derived_https_proxy() -> str | None:
    from mobe.core.runtime.ports import derived_proxy_environment

    return derived_proxy_environment(os.environ).get("HTTPS_PROXY")


def _all_proxy_only(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    clear_proxy_environment(monkeypatch)
    monkeypatch.setattr(manysys, "system_proxy_settings", lambda: {})
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    monkeypatch.setenv("ALL_PROXY", url)
    assert _derived_https_proxy() == url


def _patch_remote_example_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    real_getaddrinfo = socket.getaddrinfo

    def _resolver(host: object, *args: object, **kwargs: object) -> object:
        if isinstance(host, str) and host.endswith(".example"):
            raise socket.gaierror("synthetic remote host")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", _resolver)


def _selected_proxy_host(transport, monkeypatch: pytest.MonkeyPatch) -> str:
    _patch_remote_example_dns(monkeypatch)
    seen: list[str] = []

    def record(connection: http.client.HTTPConnection) -> None:
        seen.append(f"{connection.host}:{connection.port}")
        raise OSError("recorded")

    monkeypatch.setattr(http.client.HTTPConnection, "connect", record)
    with pytest.raises(urllib.error.URLError):
        transport.build_opener().open("http://issuer.example/.well-known/openid-configuration")
    assert len(seen) == 1
    return f"http://{seen[0]}"


def _serving_port(tmp_path: Path):
    from mobe.core.app.application.onboarding.account_lifecycle import (
        ServingOnboardingGateway,
    )

    home = tmp_path / "home"
    seed_login(home)
    app = AssemblyApp(home)
    app._assemble_onboarding()
    port = app._onboarding_port
    assert isinstance(port, ServingOnboardingGateway)
    return port


def _discover_through(transport, issuer: str):
    from mobe.core.domain.cells.kinds.user.onboarding.credentials import OidcClient
    from mobe.identity import AuthProfile

    return OidcClient(transport).fetch_endpoints(
        AuthProfile(issuer=issuer, client_id="fake-client-id")
    )


def _discovery_lines(proxy: ForwardingProxy) -> list[str]:
    return [
        line
        for line in proxy.seen
        if line.startswith("GET ") and line.endswith("/.well-known/openid-configuration")
    ]


def test_serving_assembly_transport_carries_the_derived_all_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _all_proxy_only(monkeypatch, PROXY_URL)

    port = _serving_port(tmp_path)

    assert port._transport.proxy_handler_factory is not None
    assert _selected_proxy_host(port._transport, monkeypatch) == _derived_https_proxy()


def test_serving_assembly_transport_routes_discovery_through_the_all_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_remote_example_dns(monkeypatch)
    with RecordingHttpProxy(SyntheticIssuerResponder()) as proxy:
        _all_proxy_only(monkeypatch, proxy.url)
        endpoints = _discover_through(_serving_port(tmp_path)._transport, REMOTE_ISSUER)
        assert endpoints.token_endpoint == f"{REMOTE_ISSUER}/api/token"
        assert proxy.requests == [("GET", f"{REMOTE_ISSUER}/.well-known/openid-configuration")]


def test_control_an_explicit_transport_proxy_routes_discovery_through_the_relay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mobe.identity import HttpTransport

    with ForwardingProxy() as proxy:
        _all_proxy_only(monkeypatch, proxy.url)
        with fake_oidc() as server:
            endpoints = _discover_through(HttpTransport(proxy=proxy.url), server.issuer)
    assert endpoints.token_endpoint.startswith(server.issuer)
    assert len(_discovery_lines(proxy)) == 1, proxy.seen


def test_promoted_install_transport_carries_the_derived_all_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.core.app.application.onboarding.lifecycle import promoted

    _all_proxy_only(monkeypatch, PROXY_URL)
    RecordingGateway.constructed = []
    monkeypatch.setattr(promoted, "ServingOnboardingGateway", RecordingGateway)
    runtime, application, context = promoted_inputs(tmp_path / "home")

    promoted.install_serving_port(
        runtime, application, context=context, completed=lambda: None
    )

    assert len(RecordingGateway.constructed) == 1
    assert application.installed and isinstance(application.installed[0], RecordingGateway)
    transport = RecordingGateway.constructed[0]["transport"]
    assert transport.proxy_handler_factory is not None
    assert _selected_proxy_host(transport, monkeypatch) == _derived_https_proxy()


def test_bootstrap_dispatcher_transport_carries_the_derived_all_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mobe.core.app.application.onboarding import _OnboardingAssemblyMixin
    from mobe.core.app.application.onboarding.bootstrap.dispatcher import (
        WIRE_POLICY,
        BootstrapDispatcher,
    )

    class _App(_OnboardingAssemblyMixin):
        pass

    ownerless = OwnerlessHome()
    try:
        monkeypatch.setenv("MOBE_HOME", str(ownerless.home))
        monkeypatch.setenv("HARNESS_STATE_DIR", str(ownerless.state))
        _all_proxy_only(monkeypatch, PROXY_URL)
        app = _App()
        dispatcher = BootstrapDispatcher.admit(
            app=app,
            home=ownerless.home,
            state_dir=ownerless.state,
            socket_path=ownerless.socket,
            policy=WIRE_POLICY,
        )
        try:
            gateway = app._onboarding_port
            assert gateway is not None
            transport = gateway._transport
            assert transport.proxy_handler_factory is not None
            assert _selected_proxy_host(transport, monkeypatch) == _derived_https_proxy()
        finally:
            dispatcher.close()
    finally:
        ownerless.cleanup()
