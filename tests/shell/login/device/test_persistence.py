"""login: persistence scenarios.

Decisions recorded here instead of inline:

* The hosted invite short link was retired (2026-12-09), so the T12 refresh
  persistence cases drive ``credentials.mint._refresh`` under
  ``IdentityTransactionLock`` directly against the same fake issuer while
  keeping every assertion on the credential file, atomic replace rollback,
  refresh-intent cleanup, issuer check, and generation compare-and-swap.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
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
    identity_credential_path,
    read_identity_credential,
)
from tests.fixtures.network.fake_oidc import FakeOidcConfig, fake_oidc  # noqa: E402

from .support import (
    _home,
    _seed_credential,
)


def _env(home: Path) -> dict[str, str]:
    return {"MOBE_HOME": str(home)}


def _refresh(server, home: Path, *, issuer: str | None = None) -> TokenSet:
    deadline = time.monotonic() + 10.0

    def remaining() -> float:
        return max(0.0, deadline - time.monotonic())

    with IdentityTransactionLock.acquire(home, timeout=10.0):
        return mint_module._refresh(
            home,
            issuer=server.issuer if issuer is None else issuer,
            transport=HttpTransport(),
            remaining=remaining,
            client_id="fake-client-id",
        )


def test_t10_log_redaction_still_scrubs_login_shaped_payloads() -> None:
    """login itself never logs; the shared redaction boundary must still
    eat token-shaped values if any component ever logs near one."""

    from mobe.kernel.impl.log import redact

    config = FakeOidcConfig()
    scrubbed = redact(
        {
            "event": "login",
            "access_token": config.access_token,
            "refreshToken": config.refresh_token,
            "url": f"https://x.example/callback?code={config.device_code}",
        }
    )
    rendered = json.dumps(scrubbed)
    for secret in (config.access_token, config.refresh_token, config.device_code):
        assert secret not in rendered
    assert scrubbed["access_token"] == "[REDACTED]"
    assert scrubbed["refreshToken"] == "[REDACTED]"


def test_t12_refresh_rotation_replaces_credential_atomically(tmp_path: Path) -> None:
    home = _home(tmp_path)
    with fake_oidc() as server:
        _seed_credential(home, server.issuer)
        first = read_identity_credential(_env(home), mobe_home=home)
        before = datetime.now(UTC)
        tokens = _refresh(server, home)
        after = datetime.now(UTC)
        second = read_identity_credential(_env(home), mobe_home=home)
    assert tokens.access_token == "fake-access-token-1"
    assert first.refresh_token == "fake-refresh-token-1"
    assert second.refresh_token == "fake-refresh-token-2"
    assert before.replace(microsecond=0) <= datetime.fromisoformat(second.obtained_at) <= after
    mode = identity_credential_path(_env(home), mobe_home=home).stat().st_mode & 0o777
    assert mode == 0o600


def test_t12_rotation_replace_failure_leaves_file_intact(tmp_path: Path) -> None:
    """Atomicity: if the replace step dies, the credential still holds the
    OLD refresh token — a naive in-place write would have clobbered it."""

    import os as _os

    home = _home(tmp_path)
    with fake_oidc() as server:
        _seed_credential(home, server.issuer)
        target = identity_credential_path(_env(home), mobe_home=home)
        before = target.read_bytes()
        real_replace = _os.replace

        def failing_replace(source: object, target: object, *args: object, **kwargs: object) -> None:
            if Path(str(target)).name != "login.json":
                return real_replace(source, target, *args, **kwargs)
            raise OSError("replace failed")

        _os.replace = failing_replace
        try:
            with pytest.raises(OSError, match="replace failed"):
                _refresh(server, home)
        finally:
            _os.replace = real_replace
        assert target.read_bytes() == before
        assert sorted(p.name for p in target.parent.iterdir()) == [
            "login.json",
            "refresh-intent.json",
        ]


def test_t12_refresh_failure_reports_rerun_and_keeps_file(tmp_path: Path) -> None:
    home = _home(tmp_path)
    with fake_oidc(FakeOidcConfig(refresh_error=True)) as server:
        _seed_credential(home, server.issuer)
        target = identity_credential_path(_env(home), mobe_home=home)
        before = target.read_bytes()
        with pytest.raises(RefreshError) as caught:
            _refresh(server, home)
    assert caught.value.code == "REFRESH_FAILED"
    assert "mobe login" in str(caught.value)
    assert target.read_bytes() == before
    assert not (target.parent / "refresh-intent.json").exists()


def test_t12_refresh_without_credential_is_loud(tmp_path: Path) -> None:
    home = _home(tmp_path)
    with fake_oidc() as server:
        with pytest.raises(IdentityError) as caught:
            _refresh(server, home)
        records = server.records
    assert caught.value.code == "NOT_LOGGED_IN"
    assert records == []


def test_t12_credential_from_another_issuer_refused(tmp_path: Path) -> None:
    home = _home(tmp_path)
    with fake_oidc() as server:
        _seed_credential(home, server.issuer)
        with pytest.raises(RefreshError) as caught:
            _refresh(server, home, issuer="https://auth.other.example")
    assert caught.value.code == "CREDENTIAL_ISSUER_MISMATCH"


def test_t12_refresh_interleaved_with_a_login_never_rolls_the_generation_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A login commits generation N+1 while a refresh (read at N) is on the
    wire: the rotated token is discarded, not written over the new identity."""

    from mobe.core.domain.cells.kinds.user.onboarding.credentials.oidc import OidcClient

    home = _home(tmp_path)
    path = identity_credential_path(_env(home), mobe_home=home)
    with fake_oidc() as server:
        _seed_credential(home, server.issuer)
        first = read_identity_credential(_env(home), mobe_home=home)
        real_request = OidcClient.request_json

        def request_while_a_login_commits(*args: object, **kwargs: object):
            answer = real_request(*args, **kwargs)
            data = kwargs.get("data")
            if isinstance(data, dict) and data.get("grant_type") == "refresh_token":
                record = json.loads(path.read_text(encoding="utf-8"))
                record["refreshToken"] = "the-newer-login"
                record["identityGeneration"] = first.identity_generation + 1
                path.write_text(json.dumps(record), encoding="utf-8")
            return answer

        monkeypatch.setattr(OidcClient, "request_json", request_while_a_login_commits)
        with pytest.raises(RefreshError) as caught:
            _refresh(server, home)
    assert caught.value.code == "CREDENTIAL_WRITE_CONFLICT"
    after = read_identity_credential(_env(home), mobe_home=home)
    assert after.refresh_token == "the-newer-login"
    assert after.identity_generation == first.identity_generation + 1
