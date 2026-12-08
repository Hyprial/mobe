"""``mint_invite_short_link``: what the ``/j`` answer becomes (replaces ``tests/shell/invites/test_shortlink.py``).

Decisions recorded here instead of inline:

* Each case runs the whole daemon path: one refresh at the loopback issuer
  (``MintingIssuer``), then one POST to the loopback ``/j`` with the fresh
  access token as Bearer.  The degradations map to the plan's fixed codes
  (§2.4): a non-201 answer is ``SHORT_LINK_REFUSED``, an unreachable service
  ``SHORT_LINK_UNREACHABLE``, a missing or non-https ``short`` and a non-JSON
  body ``SHORT_LINK_INVALID_ANSWER``, a digest mismatch, an oversize body and
  a 3xx keep their existing codes, and a drip that outlives the display
  budget is ``SHORT_LINK_TIMEOUT``.
* A corrupt ``login.json`` is ``SHORT_LINK_NOT_LOGGED_IN`` (plan §2.6:
  ``CREDENTIAL_UNREADABLE`` maps to it), not the CLI's former
  ``SHORT_LINK_FAILED``.
* The leak cases look for every issued token, the issuer's error-body
  markers and the ``/j`` body marker in ``repr(outcome)`` and in the captured
  logs at DEBUG; the reason must be a code from the table, never a class name.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

import pytest

from .support import (
    ACCESS_PREFIX,
    BODY_MARKERS,
    FIRST_REFRESH,
    J_BODY_MARKER,
    LINK,
    REFRESH_PREFIX,
    SHORT,
    UNREACHABLE,
    DripServer,
    JServer,
    MintingIssuer,
    assert_reason,
    local_refresh,
    login_path,
    seed_home,
    short_link,
    target_sha,
)


def test_a_201_with_the_matching_digest_returns_the_short_link(tmp_path: Path) -> None:
    with MintingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        outcome = short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)

        assert_reason(outcome, None, short=SHORT)
        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == issuer.current == REFRESH_PREFIX + "1"
        posted = j.posted()
        assert len(posted) == 1
        path, body, headers = posted[0]
        assert (path, body) == ("/j", LINK)
        assert headers["authorization"] == "Bearer " + ACCESS_PREFIX + "1"
        assert headers["content-type"].startswith("text/plain")


@pytest.mark.parametrize("status", [200, 202, 401, 403, 429, 500])
def test_a_status_other_than_201_is_refused(tmp_path: Path, status: int) -> None:
    with MintingIssuer() as issuer, JServer(status=status) as j:
        home = seed_home(tmp_path, issuer.issuer)
        outcome = short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)

        assert_reason(outcome, "SHORT_LINK_REFUSED")
        assert len(j.posted()) == 1


def test_an_unreachable_service_is_unreachable(tmp_path: Path) -> None:
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        outcome = short_link(home, issuer=issuer.issuer, endpoint=UNREACHABLE + "/j")

        assert_reason(outcome, "SHORT_LINK_UNREACHABLE")
        assert local_refresh(home) == issuer.current == REFRESH_PREFIX + "1"


def test_a_digest_mismatch_is_refused(tmp_path: Path) -> None:
    payload = {"short": SHORT, "targetSha256": "0" * 64}
    with MintingIssuer() as issuer, JServer(payload=payload) as j:
        home = seed_home(tmp_path, issuer.issuer)
        outcome = short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)

        assert_reason(outcome, "SHORT_LINK_TARGET_MISMATCH")


@pytest.mark.parametrize(
    "payload,raw",
    [
        ({"short": 7, "targetSha256": target_sha()}, None),
        ({"targetSha256": target_sha()}, None),
        ({"short": "http://short.example.test/s/abc", "targetSha256": target_sha()}, None),
        (None, b"not json at all"),
        (None, b"[1, 2]"),
    ],
    ids=["short-not-string", "short-missing", "short-not-https", "not-json", "not-object"],
)
def test_an_answer_without_a_usable_short_link_is_invalid(
    tmp_path: Path, payload: object, raw: bytes | None
) -> None:
    with MintingIssuer() as issuer, JServer(payload=payload, raw=raw) as j:
        home = seed_home(tmp_path, issuer.issuer)
        outcome = short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)

        assert_reason(outcome, "SHORT_LINK_INVALID_ANSWER")


def test_an_answer_over_4_kib_is_too_large(tmp_path: Path) -> None:
    payload = {"short": SHORT, "targetSha256": target_sha(), "pad": "x" * 5000}
    with MintingIssuer() as issuer, JServer(payload=payload) as j:
        home = seed_home(tmp_path, issuer.issuer)
        outcome = short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)

        assert_reason(outcome, "SHORT_LINK_TOO_LARGE")


def test_a_slow_drip_cannot_outlive_the_display_budget(tmp_path: Path) -> None:
    with MintingIssuer() as issuer, DripServer() as drip:
        home = seed_home(tmp_path, issuer.issuer)
        started = time.monotonic()
        outcome = short_link(
            home, issuer=issuer.issuer, endpoint=drip.endpoint, display_timeout=1.0
        )
        elapsed = time.monotonic() - started

        assert_reason(outcome, "SHORT_LINK_TIMEOUT")
        assert elapsed <= 1.6
        assert drip.requests == ["/j"]


def test_a_redirect_is_refused_and_the_token_is_not_forwarded(tmp_path: Path) -> None:
    with MintingIssuer() as issuer, JServer() as target:
        with JServer(status=302, payload={}, location=target.endpoint) as redirect:
            home = seed_home(tmp_path, issuer.issuer)
            outcome = short_link(home, issuer=issuer.issuer, endpoint=redirect.endpoint)

            assert_reason(outcome, "SHORT_LINK_REDIRECT_REFUSED")
            assert len(redirect.posted()) == 1
        assert target.posted() == []


def test_no_credential_is_not_logged_in_and_sends_nothing(tmp_path: Path) -> None:
    with MintingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        login_path(home).unlink()
        outcome = short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)

        assert_reason(outcome, "SHORT_LINK_NOT_LOGGED_IN")
        assert issuer.received == []
        assert j.posted() == []


def test_a_corrupt_credential_is_not_logged_in_and_sends_nothing(tmp_path: Path) -> None:
    with MintingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        login_path(home).write_bytes(b"\xff\xfe-not-utf8")
        outcome = short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)

        assert_reason(outcome, "SHORT_LINK_NOT_LOGGED_IN")
        assert issuer.received == []
        assert j.posted() == []


def test_a_credential_for_another_issuer_is_a_mismatch_and_sends_nothing(
    tmp_path: Path,
) -> None:
    with MintingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        outcome = short_link(home, issuer="http://127.0.0.1:1", endpoint=j.endpoint)

        assert_reason(outcome, "SHORT_LINK_ISSUER_MISMATCH")
        assert issuer.received == []
        assert j.posted() == []
        assert local_refresh(home) == FIRST_REFRESH


def _assert_nothing_leaks(issuer: MintingIssuer, outcome: object, logs: str) -> None:
    rendered = repr(outcome) + str(getattr(outcome, "reason", ""))
    for value in issuer.secrets() + list(BODY_MARKERS) + [J_BODY_MARKER]:
        assert value not in rendered
        assert value not in logs
    assert "Error" not in str(outcome.reason)  # type: ignore[attr-defined]
    assert "Exception" not in str(outcome.reason)  # type: ignore[attr-defined]


def test_a_service_error_body_and_the_token_never_leak(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    raw = f"<html>{J_BODY_MARKER}</html>".encode()
    caplog.set_level(logging.DEBUG)
    with MintingIssuer() as issuer, JServer(status=500, raw=raw) as j:
        home = seed_home(tmp_path, issuer.issuer)
        outcome = short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)

        assert_reason(outcome, "SHORT_LINK_REFUSED")
        _assert_nothing_leaks(issuer, outcome, caplog.text)


def test_an_oauth_refusal_is_relogin_and_its_description_never_leaks(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with MintingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.active = REFRESH_PREFIX + "other"
        outcome = short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)

        assert_reason(outcome, "SHORT_LINK_RELOGIN_REQUIRED")
        assert issuer.received == [FIRST_REFRESH]
        assert j.posted() == []
        _assert_nothing_leaks(issuer, outcome, caplog.text)
