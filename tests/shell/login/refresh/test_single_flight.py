"""KP-270 / KP-271: one refresh per home at a time; a lost answer is never replayed."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from mobe.core.app.login.flow import LoginError, refresh_access_token

from .support import FIRST_REFRESH, RotatingIssuer, env_for, local_refresh, seed_home


def _refresh(issuer: RotatingIssuer, home: Path, *, timeout: float = 10.0) -> str:
    return refresh_access_token(
        issuer.profile(), environ=env_for(home), mobe_home=home, timeout=timeout
    )


def test_two_concurrent_refreshes_send_different_tokens(tmp_path: Path) -> None:
    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_delay = 0.5
        outcomes: dict[str, object] = {}

        def run(name: str) -> None:
            try:
                outcomes[name] = _refresh(issuer, home)
            except LoginError as error:
                outcomes[name] = error.code

        first = threading.Thread(target=run, args=("first",))
        first.start()
        issuer.wait_for_requests(1)
        second = threading.Thread(target=run, args=("second",))
        second.start()
        first.join(10)
        second.join(10)

        assert issuer.received == [FIRST_REFRESH, "rt-1"]
        assert issuer.state.family_revoked is False
        assert sorted(outcomes.values()) == ["at-1", "at-2"]
        assert local_refresh(home) == issuer.current == "rt-2"


def test_lost_answer_is_not_replayed(tmp_path: Path) -> None:
    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.drop_responses = 1
        with pytest.raises(LoginError) as lost:
            _refresh(issuer, home)
        assert lost.value.code == "ISSUER_UNREACHABLE"
        assert issuer.current == "rt-1"

        with pytest.raises(LoginError) as again:
            _refresh(issuer, home)

        assert again.value.code == "REFRESH_INTERRUPTED"
        assert "mobe login" in str(again.value)
        assert issuer.received == [FIRST_REFRESH]
        assert issuer.state.family_revoked is False
        assert issuer.current == "rt-1"
        assert FIRST_REFRESH not in str(again.value)


@pytest.mark.parametrize("status", [502, 503])
def test_unproven_error_answer_keeps_the_intent(tmp_path: Path, status: int) -> None:
    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_status_override = status
        with pytest.raises(LoginError):
            _refresh(issuer, home)
        issuer.state.token_status_override = None

        with pytest.raises(LoginError) as again:
            _refresh(issuer, home)

        assert again.value.code == "REFRESH_INTERRUPTED"
        assert issuer.received == [FIRST_REFRESH]


def test_oauth_refusal_clears_the_intent(tmp_path: Path) -> None:
    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.active = "rt-elsewhere"
        for _ in range(2):
            with pytest.raises(LoginError) as refused:
                _refresh(issuer, home)
            assert refused.value.code == "REFRESH_FAILED"
        assert issuer.received == [FIRST_REFRESH, FIRST_REFRESH]


def test_unreachable_discovery_leaves_no_intent(tmp_path: Path) -> None:
    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.discovery_down = True
        with pytest.raises(LoginError) as offline:
            _refresh(issuer, home)
        assert offline.value.code == "DISCOVERY_UNAVAILABLE"
        issuer.state.discovery_down = False

        assert _refresh(issuer, home) == "at-1"
        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == issuer.current == "rt-1"


def test_rotation_that_could_not_be_saved_is_not_replayed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.core.app.login import flow as login_flow

    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)

        def refuse(*_args: object, **_kwargs: object) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(login_flow, "_write_credential", refuse)
        with pytest.raises(OSError):
            _refresh(issuer, home)
        monkeypatch.undo()

        with pytest.raises(LoginError) as again:
            _refresh(issuer, home)

        assert again.value.code == "REFRESH_INTERRUPTED"
        assert issuer.received == [FIRST_REFRESH]
        assert issuer.state.family_revoked is False


def test_a_newer_login_supersedes_a_stale_intent(tmp_path: Path) -> None:
    from mobe.core.app.login.flow import (
        CREDENTIAL_VERSION,
        LoginCredential,
        _write_credential,
        credential_path,
    )

    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.drop_responses = 1
        with pytest.raises(LoginError):
            _refresh(issuer, home)
        _write_credential(
            LoginCredential(
                version=CREDENTIAL_VERSION,
                issuer=issuer.issuer,
                refresh_token="rt-1",
                obtained_at="2026-12-07T00:00:00+00:00",
                identity_generation=4,
            ),
            credential_path(env_for(home), mobe_home=home),
        )

        assert _refresh(issuer, home) == "at-2"
        assert issuer.received == [FIRST_REFRESH, "rt-1"]
        assert local_refresh(home) == issuer.current == "rt-2"


def test_busy_identity_lock_sends_nothing(tmp_path: Path) -> None:
    from mobe.identity import IdentityTransactionLock

    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        with IdentityTransactionLock.acquire(home):
            with pytest.raises(LoginError) as busy:
                _refresh(issuer, home, timeout=0.3)
        assert busy.value.code == "CREDENTIAL_BUSY"
        assert issuer.received == []
        assert local_refresh(home) == FIRST_REFRESH


def test_a_generation_only_bypass_write_keeps_the_intent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from mobe.core.app.login import flow as login_flow
    from mobe.core.domain.cells.kinds.user.onboarding.credentials.oidc import OidcClient

    with RotatingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        real_request = OidcClient.request_json
        path = login_flow.credential_path(env_for(home), mobe_home=home)

        def request_then_bump(*args: object, **kwargs: object) -> object:
            answer = real_request(*args, **kwargs)
            stored = login_flow.read_login_credential(env_for(home), mobe_home=home)
            login_flow._write_credential(
                replace(stored, identity_generation=stored.identity_generation + 1), path
            )
            return answer

        monkeypatch.setattr(OidcClient, "request_json", request_then_bump)
        with pytest.raises(LoginError) as conflict:
            _refresh(issuer, home)
        assert conflict.value.code == "CREDENTIAL_WRITE_CONFLICT"
        monkeypatch.undo()

        with pytest.raises(LoginError) as again:
            _refresh(issuer, home)

        assert again.value.code == "REFRESH_INTERRUPTED"
        assert issuer.received == [FIRST_REFRESH]
        assert issuer.state.family_revoked is False
