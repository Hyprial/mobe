"""KP-270 / KP-271: one refresh per home at a time; a lost answer is never replayed.

Decisions recorded here instead of inline:

* Step 5 L2 (plan ``step5-shortlink-plan.md`` §4.2): the CLI refresh wrapper
  is gone, so the competitor is the daemon's invite short link
  (``IdentityCredentialService().mint_invite_short_link``) against the same
  rotating issuer.  The assertions keep their meaning; the access token is
  read from the Bearer the ``/j`` service received, and the old error codes
  map through the short-link table in ``credentials/mint.py``:
  ``ISSUER_UNREACHABLE`` after the intent, ``REFRESH_INTERRUPTED`` and an OAuth
  ``REFRESH_FAILED`` are ``SHORT_LINK_RELOGIN_REQUIRED`` (the fixed code that
  tells the user to log in again); ``DISCOVERY_UNAVAILABLE`` is
  ``SHORT_LINK_ISSUER_UNAVAILABLE``; ``CREDENTIAL_BUSY`` is
  ``SHORT_LINK_IDENTITY_BUSY``; ``CREDENTIAL_WRITE_CONFLICT`` is
  ``SHORT_LINK_IDENTITY_CHANGED``.  Where codes collapse, the issuer's
  received tokens and the intent file tell the cases apart.
* A write-back that raises is no longer an ``OSError`` to the caller; the
  credential write of the short-link flight (``mint.write_login_credential``)
  is made to fail and the outcome is the relogin code with the intent kept.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from tests.daemon.identity.invite_short_link.support import (
    SHORT,
    JServer,
    assert_reason,
    short_link,
)

from .support import (
    CLIENT_ID,
    FIRST_REFRESH,
    RotatingIssuer,
    env_for,
    local_refresh,
    seed_home,
)

_RELOGIN = "SHORT_LINK_RELOGIN_REQUIRED"


def _shorten(issuer: RotatingIssuer, home: Path, j: JServer, *, timeout: float = 10.0):
    return short_link(
        home,
        issuer=issuer.issuer,
        endpoint=j.endpoint,
        client_id=CLIENT_ID,
        display_timeout=10.0,
        refresh_timeout=timeout,
    )


def _bearers(j: JServer) -> list[str]:
    return sorted(headers["authorization"] for _path, _body, headers in j.posted())


def _intent(home: Path) -> Path:
    return home / "secrets" / "refresh-intent.json"


def test_two_concurrent_refreshes_send_different_tokens(tmp_path: Path) -> None:
    with RotatingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_delay = 0.5
        outcomes: dict[str, object] = {}

        def run(name: str) -> None:
            outcomes[name] = _shorten(issuer, home, j)

        first = threading.Thread(target=run, args=("first",))
        first.start()
        issuer.wait_for_requests(1)
        second = threading.Thread(target=run, args=("second",))
        second.start()
        first.join(10)
        second.join(10)

        assert issuer.received == [FIRST_REFRESH, "rt-1"]
        assert issuer.state.family_revoked is False
        for outcome in outcomes.values():
            assert_reason(outcome, None, short=SHORT)
        assert _bearers(j) == ["Bearer at-1", "Bearer at-2"]
        assert local_refresh(home) == issuer.current == "rt-2"


def test_lost_answer_is_not_replayed(tmp_path: Path) -> None:
    with RotatingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.drop_responses = 1
        lost = _shorten(issuer, home, j)
        assert_reason(lost, _RELOGIN)
        assert _intent(home).exists()
        assert issuer.current == "rt-1"

        again = _shorten(issuer, home, j)

        assert_reason(again, _RELOGIN)
        assert issuer.received == [FIRST_REFRESH]
        assert issuer.state.family_revoked is False
        assert issuer.current == "rt-1"
        assert FIRST_REFRESH not in repr(again)
        assert j.posted() == []


@pytest.mark.parametrize("status", [502, 503])
def test_unproven_error_answer_keeps_the_intent(tmp_path: Path, status: int) -> None:
    with RotatingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_status_override = status
        assert_reason(_shorten(issuer, home, j), _RELOGIN)
        issuer.state.token_status_override = None

        again = _shorten(issuer, home, j)

        assert_reason(again, _RELOGIN)
        assert issuer.received == [FIRST_REFRESH]


def test_oauth_refusal_clears_the_intent(tmp_path: Path) -> None:
    with RotatingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.active = "rt-elsewhere"
        for _ in range(2):
            assert_reason(_shorten(issuer, home, j), _RELOGIN)
            assert not _intent(home).exists()
        assert issuer.received == [FIRST_REFRESH, FIRST_REFRESH]


def test_unreachable_discovery_leaves_no_intent(tmp_path: Path) -> None:
    with RotatingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.discovery_down = True
        assert_reason(_shorten(issuer, home, j), "SHORT_LINK_ISSUER_UNAVAILABLE")
        issuer.state.discovery_down = False

        assert_reason(_shorten(issuer, home, j), None, short=SHORT)
        assert _bearers(j) == ["Bearer at-1"]
        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == issuer.current == "rt-1"


def test_rotation_that_could_not_be_saved_is_not_replayed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.core.domain.cells.kinds.user.onboarding.credentials import mint as mint_module

    with RotatingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)

        def refuse(*_args: object, **_kwargs: object) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(mint_module, "write_login_credential", refuse)
        assert_reason(_shorten(issuer, home, j), _RELOGIN)
        monkeypatch.undo()

        again = _shorten(issuer, home, j)

        assert_reason(again, _RELOGIN)
        assert issuer.received == [FIRST_REFRESH]
        assert issuer.state.family_revoked is False
        assert local_refresh(home) == FIRST_REFRESH


def test_a_newer_login_supersedes_a_stale_intent(tmp_path: Path) -> None:
    from mobe.identity import (
        CREDENTIAL_VERSION,
        IdentityCredential,
        identity_credential_path,
        write_identity_credential,
    )

    with RotatingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.drop_responses = 1
        assert_reason(_shorten(issuer, home, j), _RELOGIN)
        write_identity_credential(
            IdentityCredential(
                version=CREDENTIAL_VERSION,
                issuer=issuer.issuer,
                refresh_token="rt-1",
                obtained_at="2026-12-07T00:00:00+00:00",
                identity_generation=4,
            ),
            identity_credential_path(env_for(home), mobe_home=home),
        )

        assert_reason(_shorten(issuer, home, j), None, short=SHORT)
        assert _bearers(j) == ["Bearer at-2"]
        assert issuer.received == [FIRST_REFRESH, "rt-1"]
        assert local_refresh(home) == issuer.current == "rt-2"


def test_busy_identity_lock_sends_nothing(tmp_path: Path) -> None:
    from mobe.identity import IdentityTransactionLock

    with RotatingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        with IdentityTransactionLock.acquire(home):
            busy = _shorten(issuer, home, j, timeout=0.3)
        assert_reason(busy, "SHORT_LINK_IDENTITY_BUSY")
        assert issuer.received == []
        assert j.posted() == []
        assert local_refresh(home) == FIRST_REFRESH


def test_a_generation_only_bypass_write_keeps_the_intent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from mobe.core.domain.cells.kinds.user.onboarding.credentials.oidc import OidcClient
    from mobe.identity import (
        identity_credential_path,
        read_identity_credential,
        write_identity_credential,
    )

    with RotatingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        real_request = OidcClient.request_json
        path = identity_credential_path(env_for(home), mobe_home=home)

        def request_then_bump(*args: object, **kwargs: object) -> object:
            answer = real_request(*args, **kwargs)
            stored = read_identity_credential(env_for(home), mobe_home=home)
            write_identity_credential(
                replace(stored, identity_generation=stored.identity_generation + 1), path
            )
            return answer

        monkeypatch.setattr(OidcClient, "request_json", request_then_bump)
        assert_reason(_shorten(issuer, home, j), "SHORT_LINK_IDENTITY_CHANGED")
        monkeypatch.undo()

        again = _shorten(issuer, home, j)

        assert_reason(again, _RELOGIN)
        assert issuer.received == [FIRST_REFRESH]
        assert issuer.state.family_revoked is False
