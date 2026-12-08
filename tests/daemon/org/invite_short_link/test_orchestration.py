"""``invite_short_link``: the app-layer orchestration over the identity port.

Decisions recorded here instead of inline:

* Shape follows ``logout_issuer_revocation`` (plan §2.4 ③):
  ``invite_short_link(home, link, *, identity_factory, profile_resolver,
  transport, endpoint) -> {"short", "shortLinkReason"}``.  A missing
  dependency or an empty identity issuer is ``SHORT_LINK_NOT_LOGGED_IN`` and
  nothing is asked of the identity; the function never raises.
* The issuer comes from the home's identity snapshot and the client id from
  ``profile_resolver(home)`` (Q3); both, the link, the transport and the
  endpoint reach the port unchanged.
* An unexpected exception from the port is ``SHORT_LINK_FAILED``: the code
  only, never the exception's class or text.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from .support import (
    ISSUER,
    LINK,
    REASONS,
    SHORT,
    UNREACHABLE_ENDPOINT,
    FakeIdentity,
    invites,
    profile_resolver_for,
    seed_login,
    seed_settings,
)

NOT_LOGGED_IN = {"short": None, "shortLinkReason": "SHORT_LINK_NOT_LOGGED_IN"}


def _call(home: Path, **overrides):
    from mobe.identity import HttpTransport

    arguments = {
        "identity_factory": overrides.pop("identity_factory", None),
        "profile_resolver": overrides.pop("profile_resolver", profile_resolver_for()),
        "transport": overrides.pop("transport", HttpTransport()),
        "endpoint": overrides.pop("endpoint", UNREACHABLE_ENDPOINT),
    }
    assert not overrides
    return invites().invite_short_link(home, LINK, **arguments)


@pytest.mark.parametrize("missing", ["identity_factory", "profile_resolver", "transport"])
def test_a_missing_dependency_is_not_logged_in_and_asks_nothing(
    tmp_path: Path, missing: str
) -> None:
    home = tmp_path / "home"
    seed_login(home)
    fake = FakeIdentity()
    arguments = {"identity_factory": lambda: fake, missing: None}

    result = _call(home, **arguments)

    assert result == NOT_LOGGED_IN
    assert fake.calls == []


@pytest.mark.parametrize("seed", ["no-settings", "no-issuer"])
def test_an_empty_identity_issuer_is_not_logged_in_and_asks_nothing(
    tmp_path: Path, seed: str
) -> None:
    import json

    home = tmp_path / "home"
    home.mkdir()
    if seed == "no-issuer":
        (home / "settings.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
    fake = FakeIdentity()

    result = _call(home, identity_factory=lambda: fake)

    assert result == NOT_LOGGED_IN
    assert fake.calls == []


def test_the_port_gets_the_snapshot_issuer_and_the_profile_client_id(tmp_path: Path) -> None:
    from mobe.identity import HttpTransport

    home = tmp_path / "home"
    seed_settings(home)
    fake = FakeIdentity()
    resolver = profile_resolver_for("client-from-profile")
    transport = HttpTransport(proxy="http://127.0.0.1:9")

    result = _call(
        home,
        identity_factory=lambda: fake,
        profile_resolver=resolver,
        transport=transport,
        endpoint="http://127.0.0.1:9/j-override",
    )

    assert result == {"short": SHORT, "shortLinkReason": None}
    assert len(fake.calls) == 1
    kwargs = fake.calls[0]
    assert kwargs["home"] == home
    assert kwargs["link"] == LINK
    assert kwargs["issuer"] == ISSUER
    assert kwargs["client_id"] == "client-from-profile"
    assert kwargs["transport"] == transport
    assert kwargs["endpoint"] == "http://127.0.0.1:9/j-override"
    assert resolver.seen == [home]


def test_a_fixed_reason_from_the_port_passes_through(tmp_path: Path) -> None:
    home = tmp_path / "home"
    seed_settings(home)
    fake = FakeIdentity(SimpleNamespace(short=None, reason="SHORT_LINK_TIMEOUT"))

    result = _call(home, identity_factory=lambda: fake)

    assert result == {"short": None, "shortLinkReason": "SHORT_LINK_TIMEOUT"}


def test_an_unexpected_port_exception_is_failed_and_never_raised(tmp_path: Path) -> None:
    home = tmp_path / "home"
    seed_settings(home)
    fake = FakeIdentity(error=RuntimeError("Bearer access-secret-marker-9"))

    result = _call(home, identity_factory=lambda: fake)

    assert result == {"short": None, "shortLinkReason": "SHORT_LINK_FAILED"}
    assert "access-secret-marker-9" not in repr(result)
    assert "RuntimeError" not in repr(result)


def test_a_failing_identity_factory_never_raises(tmp_path: Path) -> None:
    home = tmp_path / "home"
    seed_settings(home)

    def broken():
        raise RuntimeError("factory-secret-marker")

    result = _call(home, identity_factory=broken)

    assert result["short"] is None
    assert result["shortLinkReason"] in REASONS
    assert "factory-secret-marker" not in repr(result)
