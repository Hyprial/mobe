"""Fixtures for the ``org.invite`` short-link fields and their assembly (step 5 L1).

Decisions recorded here instead of inline:

* Rulings (t1rd 2026-12-08): B1, the short link joins the ``org.invite``
  answer as ``short`` (string or null) and ``shortLinkReason`` (null or a
  fixed code), both required, always on.  Q3: the client id is
  ``profile_resolver(home).client_id``; the issuer is
  ``read_identity_snapshot(home).issuer``.  Q6: the endpoint is an assembly
  constant overridable by ``MOBE_SHORTLINK_ENDPOINT``.
* Interface assumptions the plan leaves open, fixed once here and listed in
  the tester report: the app-layer package is
  ``mobe.core.app.application.invites`` exporting ``invite_short_link`` and
  ``InviteShortLinks``; ``InviteShortLinks`` takes and exposes
  ``identity_factory``, ``profile_resolver``, ``transport`` and ``endpoint``;
  the assembly points attach it to the application as
  ``SHORT_LINKS_ATTRIBUTE``; the handler reads the home from
  ``app.mobe_home``.  ``invites()`` imports the package at call time so a
  missing module fails each test on its own.
* ``AssemblyApp``, ``seed_login``, ``RecordingGateway`` and
  ``promoted_inputs`` are copied from ``tests/daemon/identity/transport_proxy``
  because that support imports ``tests/shell/login/oidc_merge`` (removed in
  L2).  ``seed_login`` takes the issuer so a loopback issuer can be used.
* ``FakeIdentity`` records every ``mint_invite_short_link`` call and answers a
  configured outcome or raises a configured exception; it never touches the
  network.
* Every test that could reach the network once the implementation exists
  sets ``MOBE_SHORTLINK_ENDPOINT`` to a closed loopback port or a loopback
  fake; nothing reaches the real short-link service.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

from mobe.core.app.application.onboarding import _OnboardingAssemblyMixin

SHORT_LINKS_ATTRIBUTE = "_invite_short_links"
ISSUER = "https://issuer.example.test"
UNREACHABLE_ENDPOINT = "http://127.0.0.1:9/j"
SHORT = "https://short.example.test/s/abc"
LINK = "https://invite.example.test/join#v2.example-payload"
SPACE_ID = "space-0001"
ACL_SPACE_ID = "space-0002"

REASONS = frozenset(
    {
        "SHORT_LINK_NOT_LOGGED_IN",
        "SHORT_LINK_RELOGIN_REQUIRED",
        "SHORT_LINK_TIMEOUT",
        "SHORT_LINK_TOO_LARGE",
        "SHORT_LINK_TARGET_MISMATCH",
        "SHORT_LINK_REDIRECT_REFUSED",
        "SHORT_LINK_FAILED",
        "SHORT_LINK_REFUSED",
        "SHORT_LINK_UNREACHABLE",
        "SHORT_LINK_INVALID_ANSWER",
        "SHORT_LINK_IDENTITY_BUSY",
        "SHORT_LINK_ISSUER_UNAVAILABLE",
        "SHORT_LINK_ISSUER_MISMATCH",
        "SHORT_LINK_IDENTITY_CHANGED",
    }
)


def invites() -> ModuleType:
    return importlib.import_module("mobe.core.app.application.invites")


def invite_result(link: str = LINK) -> dict[str, Any]:
    """An ``org.invite`` answer as ``ipc_org_invite`` returns it today."""

    return {
        "org": "group-mobe-dev",
        "spaceId": SPACE_ID,
        "aclSpaceId": ACL_SPACE_ID,
        "user": "user:bob@example",
        "link": link,
        "deepLink": "mobe://join#v2.example-payload",
        "command": f"mobe org join '{link}'",
        "invite": "mobe-invite:v2:example-payload",
        "expiresAt": "2026-12-15T00:00:00+00:00",
        "member": {"spaceId": SPACE_ID, "user": "user:bob@example", "mode": "rw"},
        "aclMember": {"spaceId": ACL_SPACE_ID, "user": "user:bob@example", "mode": "ro"},
    }


class AssemblyApp(_OnboardingAssemblyMixin):
    """The attributes the real assembly mixin reads from its application."""

    def __init__(self, home: Path) -> None:
        self.mobe_home = home
        self.state_dir = home / "state"
        self.epoch = "serving-epoch-1"
        self.stop_requests: list[str] = []

    def _request_stop(self, source: str, signal_number: int | None = None) -> None:
        self.stop_requests.append(source)


def seed_settings(home: Path, issuer: str = ISSUER) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "settings.json").write_text(
        json.dumps(
            {
                "identityIssuer": issuer,
                "identityMode": "oidc",
                "owner": "alice",
                "userId": "subject-1",
                "username": "alice",
            }
        ),
        encoding="utf-8",
    )


def seed_login(home: Path, issuer: str = ISSUER) -> None:
    seed_settings(home, issuer)
    (home / "secrets").mkdir(exist_ok=True)
    (home / "secrets" / "login.json").write_text(
        json.dumps({"version": 1, "issuer": issuer, "refreshToken": "token-abc"}),
        encoding="utf-8",
    )


class RecordingGateway:
    """Stand-in for the serving gateway class that records its construction."""

    constructed: list[dict[str, Any]] = []

    def __init__(self, **kwargs: Any) -> None:
        RecordingGateway.constructed.append(kwargs)
        self._transport = kwargs.get("transport")

    def migrate_generation(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def promoted_inputs(home: Path) -> tuple[Any, Any, Any]:
    """A runtime, an application and a context the promoted install accepts."""

    runtime = SimpleNamespace(
        operation_service=None,
        home=home,
        state_dir=home / "state",
        claimed_operation_id="operation-1",
        adopt_promoted_surface=lambda _surface: None,
    )
    installed: list[Any] = []
    application = SimpleNamespace(
        install_onboarding=installed.append,
        _request_stop=lambda *_args: None,
        installed=installed,
        mobe_home=home,
    )
    context = SimpleNamespace(
        surface=SimpleNamespace(
            home_binding=str(home),
            host_control_session_id="host-control-1",
            view_session_id="view-1",
        ),
        owner="alice",
    )
    return runtime, application, context


class FakeIdentity:
    """Records short-link calls; answers ``outcome`` or raises ``error``."""

    def __init__(self, outcome: Any = None, error: BaseException | None = None) -> None:
        self.outcome = outcome if outcome is not None else SimpleNamespace(short=SHORT, reason=None)
        self.error = error
        self.calls: list[dict[str, Any]] = []
        self.closed = 0

    def mint_invite_short_link(self, home: Path, link: str, **kwargs: Any) -> Any:
        self.calls.append({"home": Path(home), "link": link, **kwargs})
        if self.error is not None:
            raise self.error
        return self.outcome

    def close(self) -> None:
        self.closed += 1


def profile_resolver_for(client_id: str = "client-from-profile"):
    from mobe.identity import AuthProfile

    seen: list[Path] = []

    def resolve(home: Path):
        seen.append(Path(home))
        return AuthProfile(issuer=ISSUER, client_id=client_id)

    resolve.seen = seen  # type: ignore[attr-defined]
    return resolve
