"""Daemon assembly points derive the issuer transport proxy from ALL_PROXY (step 4, Q2).

Decision record (t1rd 2026-12-08, Q2): the transport handed to the one OIDC
client is chosen at the assembly points -- ``_assemble_onboarding``, the
promoted install and the bootstrap dispatcher -- by filling
``HttpTransport.proxy`` from ``derived_proxy_environment(os.environ)``.  The
domain client never reads the environment.  On an ALL_PROXY-only host the
derived https proxy must therefore be on the assembled transport, and a
discovery made with that transport must pass through the proxy.

Every case first asserts that the derivation itself yields the proxy, so an
empty derivation cannot pass as ``None == None``.  The explicit-proxy case is a
control that is green before the change: it proves the relay fixture can see a
proxied discovery.  The control runs under the same ALL_PROXY-only environment
as the red cases: without any proxy variable urllib consults the platform's
proxy exceptions (on the macOS host this was written on,
``proxy_bypass("127.0.0.1")`` is True), which would bypass the relay for
reasons unrelated to the transport.  The environment is set before each
assembly runs.
"""

from __future__ import annotations

import http.server
import json
import os
from pathlib import Path
import socket
import threading
import urllib.parse
import urllib.request

import pytest

from mobe.kernel import manysys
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
    from mobe.identity import derived_proxy_environment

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

    class _Recorder(urllib.request.HTTPHandler):
        def http_open(self, req: urllib.request.Request) -> object:
            seen.append(req.host)
            raise OSError("recorded")

    with pytest.raises(urllib.request.URLError):
        transport.build_opener(_Recorder()).open("http://issuer.example/.well-known/openid-configuration")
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
    remote_issuer = "http://issuer.example"
    seen: list[str] = []

    class _DiscoveryProxyHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            return None

        def do_GET(self) -> None:
            seen.append(f"GET {self.path}")
            body = json.dumps(
                {
                    "issuer": remote_issuer,
                    "device_authorization_endpoint": f"{remote_issuer}/api/device",
                    "token_endpoint": f"{remote_issuer}/api/token",
                    "userinfo_endpoint": f"{remote_issuer}/api/userinfo",
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    host = urllib.parse.urlsplit(PROXY_URL).hostname or "localhost"
    proxy_server = http.server.ThreadingHTTPServer((host, 0), _DiscoveryProxyHandler)
    proxy_url = f"http://{host}:{proxy_server.server_address[1]}"
    thread = threading.Thread(target=proxy_server.serve_forever, daemon=True)
    thread.start()
    try:
        _all_proxy_only(monkeypatch, proxy_url)
        port = _serving_port(tmp_path)
        endpoints = _discover_through(port._transport, remote_issuer)
    finally:
        proxy_server.shutdown()
        proxy_server.server_close()
        thread.join(timeout=2.0)
    assert endpoints.token_endpoint.startswith(remote_issuer)
    assert seen == [f"GET {remote_issuer}/.well-known/openid-configuration"]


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
