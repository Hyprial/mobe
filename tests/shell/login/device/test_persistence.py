"""login: persistence scenarios.

Decisions recorded here instead of inline:

* Step 5 L2 (plan ``step5-shortlink-plan.md`` §4.2): the T12 cases drove the
  CLI refresh wrapper, which is gone; they now drive the credential port's
  invite short link (``IdentityCredentialService().mint_invite_short_link``)
  against the same fake issuer and keep their assertions on the credential
  file.  The access token is the Bearer the ``/j`` service received.  The
  CLI's error codes become the short link's fixed codes: ``REFRESH_FAILED``
  (an OAuth refusal) is ``SHORT_LINK_RELOGIN_REQUIRED``, ``NOT_LOGGED_IN`` is
  ``SHORT_LINK_NOT_LOGGED_IN``, ``CREDENTIAL_ISSUER_MISMATCH`` is
  ``SHORT_LINK_ISSUER_MISMATCH`` and ``CREDENTIAL_WRITE_CONFLICT`` is
  ``SHORT_LINK_IDENTITY_CHANGED``; the "re-run mobe login" wording is the
  fixed code itself.  A failed replace is the relogin code with the intent
  kept, not an ``OSError``.  The port takes no clock, so the rotation checks
  that ``obtainedAt`` is the time of the refresh instead of an injected one.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mobe.identity import identity_credential_path, read_identity_credential
from tests.daemon.identity.invite_short_link.support import (
    SHORT,
    JServer,
    assert_reason,
    short_link,
)
from tests.fixtures.network.fake_oidc import FakeOidcConfig, fake_oidc  # noqa: E402

from .support import (
    _home,
    _seed_credential,
)

def _env(home: Path) -> dict[str, str]:
    return {"MOBE_HOME": str(home)}


def _shorten(server, home: Path, j: JServer, *, issuer: str | None = None):
    return short_link(
        home,
        issuer=server.issuer if issuer is None else issuer,
        endpoint=j.endpoint,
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


# -- T12: refresh — rotation replaces atomically; failure keeps the file ----------------


def test_t12_refresh_rotation_replaces_credential_atomically(tmp_path: Path) -> None:
    home = _home(tmp_path)
    with fake_oidc() as server, JServer() as j:
        _seed_credential(home, server.issuer)
        first = read_identity_credential(_env(home), mobe_home=home)
        before = datetime.now(UTC)
        outcome = _shorten(server, home, j)
        after = datetime.now(UTC)
        second = read_identity_credential(_env(home), mobe_home=home)
        posted = j.posted()
    assert_reason(outcome, None, short=SHORT)
    assert [headers["authorization"] for _p, _b, headers in posted] == [
        "Bearer fake-access-token-1"
    ]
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
    with fake_oidc() as server, JServer() as j:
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
            outcome = _shorten(server, home, j)
        finally:
            _os.replace = real_replace
        assert_reason(outcome, "SHORT_LINK_RELOGIN_REQUIRED")
        assert j.posted() == []
        assert target.read_bytes() == before
        assert sorted(p.name for p in target.parent.iterdir()) == [
            "login.json",
            "refresh-intent.json",
        ]


def test_t12_refresh_failure_reports_rerun_and_keeps_file(tmp_path: Path) -> None:
    home = _home(tmp_path)
    with fake_oidc(FakeOidcConfig(refresh_error=True)) as server, JServer() as j:
        _seed_credential(home, server.issuer)
        target = identity_credential_path(_env(home), mobe_home=home)
        before = target.read_bytes()
        outcome = _shorten(server, home, j)
    assert_reason(outcome, "SHORT_LINK_RELOGIN_REQUIRED")
    assert target.read_bytes() == before
    assert not (target.parent / "refresh-intent.json").exists()


def test_t12_refresh_without_credential_is_loud(tmp_path: Path) -> None:
    home = _home(tmp_path)
    with fake_oidc() as server, JServer() as j:
        outcome = _shorten(server, home, j)
        records = server.records
    assert_reason(outcome, "SHORT_LINK_NOT_LOGGED_IN")
    assert records == []


def test_t12_credential_from_another_issuer_refused(tmp_path: Path) -> None:
    home = _home(tmp_path)
    with fake_oidc() as server, JServer() as j:
        _seed_credential(home, server.issuer)
        outcome = _shorten(server, home, j, issuer="https://auth.other.example")
    assert_reason(outcome, "SHORT_LINK_ISSUER_MISMATCH")


def test_t12_refresh_interleaved_with_a_login_never_rolls_the_generation_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A login commits generation N+1 while a refresh (read at N) is on the
    wire: the rotated token is discarded, not written over the new identity."""

    from mobe.core.domain.cells.kinds.user.onboarding.credentials.oidc import OidcClient

    home = _home(tmp_path)
    path = identity_credential_path(_env(home), mobe_home=home)
    with fake_oidc() as server, JServer() as j:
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
        outcome = _shorten(server, home, j)
    assert_reason(outcome, "SHORT_LINK_IDENTITY_CHANGED")
    after = read_identity_credential(_env(home), mobe_home=home)
    assert after.refresh_token == "the-newer-login"
    assert after.identity_generation == first.identity_generation + 1
