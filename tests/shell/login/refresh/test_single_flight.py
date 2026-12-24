"""KP-270 / KP-271: one refresh per home at a time; a lost answer is never replayed.

Decisions recorded here instead of inline:

* The hosted invite short link was retired (2026-12-09), so these single-flight
  tests drive ``credentials.mint._refresh`` under ``IdentityTransactionLock``
  directly against the same rotating issuer.  All KP-270 / KP-271 invariants
  (mutual exclusion, durable refresh intent, OAuth refusal clearing intent,
  discovery failure leaving no intent, write-back failure and generation
  conflict keeping intent, newer login superseding stale intent, busy lock
  sending nothing) stay pinned.
"""

from __future__ import annotations

import http.client
import threading
import time
from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.user.onboarding.credentials import mint as mint_module
from mobe.core.domain.cells.kinds.user.onboarding.credentials.refresh import (
    RefreshError,
    TokenSet,
)
from mobe.identity import (
    HttpTransport,
    IdentityError,
    IdentityTransactionLock,
)
from mobe.kernel import IdentityTransactionBusy

from .support import (
    CLIENT_ID,
    FIRST_REFRESH,
    RotatingIssuer,
    env_for,
    local_refresh,
    seed_home,
)


def _refresh_home(issuer: RotatingIssuer, home: Path, *, timeout: float = 10.0) -> TokenSet:
    deadline = time.monotonic() + timeout

    def remaining() -> float:
        return max(0.0, deadline - time.monotonic())

    with IdentityTransactionLock.acquire(home, timeout=timeout):
        return mint_module._refresh(
            home,
            issuer=issuer.issuer,
            transport=HttpTransport(),
            remaining=remaining,
            client_id=CLIENT_ID,
        )


def _intent(home: Path) -> Path:
    return home / "secrets" / "refresh-intent.json"


def test_two_concurrent_refreshes_send_different_tokens(tmp_path: Path) -> None:
    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_delay = 0.5
        outcomes: dict[str, TokenSet] = {}
        errors: list[BaseException] = []

        def run(name: str) -> None:
            try:
                outcomes[name] = _refresh_home(issuer, home)
            except BaseException as error:
                errors.append(error)

        first = threading.Thread(target=run, args=("first",))
        first.start()
        issuer.wait_for_requests(1)
        second = threading.Thread(target=run, args=("second",))
        second.start()
        first.join(10)
        second.join(10)

        assert errors == []
        assert issuer.received == [FIRST_REFRESH, "rt-1"]
        assert issuer.state.family_revoked is False
        assert sorted(token.access_token for token in outcomes.values()) == ["at-1", "at-2"]
        assert local_refresh(home) == issuer.current == "rt-2"


def test_lost_answer_is_not_replayed(tmp_path: Path) -> None:
    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.drop_responses = 1
        with pytest.raises((IdentityError, OSError, http.client.HTTPException)):
            _refresh_home(issuer, home)
        assert _intent(home).exists()
        assert issuer.current == "rt-1"

        with pytest.raises(RefreshError) as again:
            _refresh_home(issuer, home)

        assert again.value.code == "REFRESH_INTERRUPTED"
        assert issuer.received == [FIRST_REFRESH]
        assert issuer.state.family_revoked is False
        assert issuer.current == "rt-1"
        assert FIRST_REFRESH not in repr(again.value)


@pytest.mark.parametrize("status", [502, 503])
def test_unproven_error_answer_keeps_the_intent(tmp_path: Path, status: int) -> None:
    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_status_override = status
        with pytest.raises(RefreshError) as first:
            _refresh_home(issuer, home)
        assert first.value.code == "REFRESH_FAILED"
        assert first.value.oauth_refused is False
        issuer.state.token_status_override = None

        with pytest.raises(RefreshError) as again:
            _refresh_home(issuer, home)

        assert again.value.code == "REFRESH_INTERRUPTED"
        assert issuer.received == [FIRST_REFRESH]


def test_oauth_refusal_clears_the_intent(tmp_path: Path) -> None:
    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.active = "rt-elsewhere"
        for _ in range(2):
            with pytest.raises(RefreshError) as caught:
                _refresh_home(issuer, home)
            assert caught.value.code == "REFRESH_FAILED"
            assert caught.value.oauth_refused is True
            assert not _intent(home).exists()
        assert issuer.received == [FIRST_REFRESH, FIRST_REFRESH]


def test_unreachable_discovery_leaves_no_intent(tmp_path: Path) -> None:
    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.discovery_down = True
        with pytest.raises(IdentityError) as caught:
            _refresh_home(issuer, home)
        assert caught.value.code == "DISCOVERY_UNAVAILABLE"
        assert not _intent(home).exists()
        issuer.state.discovery_down = False

        tokens = _refresh_home(issuer, home)
        assert tokens.access_token == "at-1"
        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == issuer.current == "rt-1"


def test_rotation_that_could_not_be_saved_is_not_replayed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)

        def refuse(*_args: object, **_kwargs: object) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(mint_module, "write_login_credential", refuse)
        with pytest.raises(OSError, match="disk full"):
            _refresh_home(issuer, home)
        monkeypatch.undo()

        with pytest.raises(RefreshError) as again:
            _refresh_home(issuer, home)

        assert again.value.code == "REFRESH_INTERRUPTED"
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

    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.drop_responses = 1
        with pytest.raises((IdentityError, OSError, http.client.HTTPException)):
            _refresh_home(issuer, home)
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

        tokens = _refresh_home(issuer, home)
        assert tokens.access_token == "at-2"
        assert issuer.received == [FIRST_REFRESH, "rt-1"]
        assert local_refresh(home) == issuer.current == "rt-2"


def test_busy_identity_lock_sends_nothing(tmp_path: Path) -> None:
    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        with IdentityTransactionLock.acquire(home):
            with pytest.raises(IdentityTransactionBusy):
                _refresh_home(issuer, home, timeout=0.3)
        assert issuer.received == []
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

    with RotatingIssuer() as issuer:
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
        with pytest.raises(RefreshError) as conflict:
            _refresh_home(issuer, home)
        assert conflict.value.code == "CREDENTIAL_WRITE_CONFLICT"
        monkeypatch.undo()

        with pytest.raises(RefreshError) as again:
            _refresh_home(issuer, home)

        assert again.value.code == "REFRESH_INTERRUPTED"
        assert issuer.received == [FIRST_REFRESH]
        assert issuer.state.family_revoked is False
