"""The assembly points attach ``InviteShortLinks`` with the gateway's dependencies.

Decisions recorded here instead of inline:

* A7 / plan §2.4 ④: ``_assemble_onboarding`` and the promoted install build
  one ``InviteShortLinks`` with ``IdentityCredentialService``,
  ``default_profile_resolver``, ``issuer_transport(os.environ)`` and the
  endpoint, and attach it to the application.  The serving case compares the
  transport with the one the onboarding gateway got; both cases run on an
  ALL_PROXY-only environment and check the derived proxy, asserting the
  derivation first.
* Q6: ``MOBE_SHORTLINK_ENDPOINT`` overrides the endpoint; without it the
  endpoint is ``SHORT_LINK_ENDPOINT`` (imported, never spelled here; t257
  2026-12-08 allowlist zero growth), an https URL ending in ``/j``.  Nothing is sent by assembly.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from .support import (
    SHORT_LINKS_ATTRIBUTE,
    UNREACHABLE_ENDPOINT,
    AssemblyApp,
    RecordingGateway,
    invites,
    promoted_inputs,
    seed_login,
)

PROXY_URL = "http://127.0.0.1:9"
_PROXY_NAMES = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy")


def _all_proxy_only(monkeypatch: pytest.MonkeyPatch) -> str:
    from mobe.identity import derived_proxy_environment

    for name in _PROXY_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    monkeypatch.setenv("ALL_PROXY", PROXY_URL)
    derived = derived_proxy_environment(os.environ).get("HTTPS_PROXY")
    assert derived == PROXY_URL
    return derived


def _serving(tmp_path: Path) -> AssemblyApp:
    from mobe.core.app.application.onboarding.account_lifecycle import (
        ServingOnboardingGateway,
    )

    home = tmp_path / "home"
    seed_login(home)
    app = AssemblyApp(home)
    app._assemble_onboarding()
    assert isinstance(app._onboarding_port, ServingOnboardingGateway)
    return app


def _assert_dependencies(links, transport_proxy: str) -> None:
    from mobe.core.app.application.onboarding.service import default_profile_resolver
    from mobe.identity import IdentityCredentialService

    assert isinstance(links, invites().InviteShortLinks)
    assert links.identity_factory is IdentityCredentialService
    assert links.profile_resolver is default_profile_resolver
    assert links.transport.proxy == transport_proxy


def test_serving_assembly_attaches_the_short_links_with_the_gateway_dependencies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    derived = _all_proxy_only(monkeypatch)
    monkeypatch.setenv("MOBE_SHORTLINK_ENDPOINT", UNREACHABLE_ENDPOINT)

    app = _serving(tmp_path)

    links = getattr(app, SHORT_LINKS_ATTRIBUTE, None)
    _assert_dependencies(links, derived)
    assert links.transport == app._onboarding_port._transport
    assert links.endpoint == UNREACHABLE_ENDPOINT


def test_serving_assembly_endpoint_defaults_to_an_https_j_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _all_proxy_only(monkeypatch)
    monkeypatch.delenv("MOBE_SHORTLINK_ENDPOINT", raising=False)

    app = _serving(tmp_path)

    from mobe.core.app.invites.shortlink import SHORT_LINK_ENDPOINT

    links = getattr(app, SHORT_LINKS_ATTRIBUTE, None)
    assert links is not None
    assert links.endpoint == SHORT_LINK_ENDPOINT
    assert links.endpoint.startswith("https://")
    assert links.endpoint.endswith("/j")


def test_promoted_install_attaches_the_short_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.core.app.application.onboarding.lifecycle import promoted

    derived = _all_proxy_only(monkeypatch)
    monkeypatch.setenv("MOBE_SHORTLINK_ENDPOINT", UNREACHABLE_ENDPOINT)
    RecordingGateway.constructed = []
    monkeypatch.setattr(promoted, "ServingOnboardingGateway", RecordingGateway)
    runtime, application, context = promoted_inputs(tmp_path / "home")

    promoted.install_serving_port(runtime, application, context=context, completed=lambda: None)

    assert len(RecordingGateway.constructed) == 1
    links = getattr(application, SHORT_LINKS_ATTRIBUTE, None)
    _assert_dependencies(links, derived)
    assert links.transport == RecordingGateway.constructed[0]["transport"]
    assert links.endpoint == UNREACHABLE_ENDPOINT
