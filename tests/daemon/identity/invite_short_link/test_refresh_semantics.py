"""The short link spends the refresh through the one KP-270/271/273 flight.

Decisions recorded here instead of inline:

* KP-270: two concurrent short links in the daemon send different refresh
  tokens and the family is never revoked; a short link racing the org-join
  mint does the same (it replaces the CLI competitor in
  ``org_join_mint/test_single_flight.py``).  The first caller starts and the
  second starts once the issuer has seen the first request.
* KP-271 with Q10 (t1rd 2026-12-08): a lost answer or a 5xx leaves the intent
  on disk, so the first attempt already says ``SHORT_LINK_RELOGIN_REQUIRED``
  and the second sends nothing new.  A failure before the intent is written
  (discovery 5xx or 3xx, unreachable issuer) is
  ``SHORT_LINK_ISSUER_UNAVAILABLE`` and the next attempt still refreshes.
* KP-273: a token 3xx is never followed, the stored refresh is unchanged, and
  since the intent is kept the result is ``SHORT_LINK_RELOGIN_REQUIRED``.  A
  discovery 3xx reaches discovery, leaves the credential bytes unchanged and
  sends no token (step 5 L2: carried over from the deleted
  ``tests/shell/login/oidc_merge/test_refresh_redirect.py``).
* A busy identity lock sends nothing.  Assumption: the lock wait is bounded
  by ``refresh_timeout`` (plan §1.3: ``min(10 s, budget)``), so the busy
  answer arrives inside a longer ``display_timeout``.
* The write-failure branch of KP-271 is not covered: making the credential
  write fail also makes the intent write fail first, which is the pre-intent
  case.  Recorded in the tester report.
"""

from __future__ import annotations

import threading
from pathlib import Path

from tests.daemon.identity.org_join_mint.support import UID

from .support import (
    ACCESS_PREFIX,
    FIRST_REFRESH,
    REFRESH_PREFIX,
    SHORT,
    UNREACHABLE,
    JServer,
    MintingIssuer,
    RedirectingIssuer,
    ThreadLockHolder,
    assert_reason,
    local_refresh,
    login_path,
    mint,
    seed_home,
    require_short_link_port,
    short_link,
)


def _run(outcomes: dict[str, object], key: str, call) -> threading.Thread:
    def body() -> None:
        try:
            outcomes[key] = call()
        except Exception as error:
            outcomes[key] = error

    thread = threading.Thread(target=body)
    thread.start()
    return thread


def test_kp270_two_concurrent_short_links_send_different_refresh_tokens(
    tmp_path: Path,
) -> None:
    require_short_link_port()
    with MintingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_delay = 0.5
        outcomes: dict[str, object] = {}
        call = lambda: short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)  # noqa: E731
        first = _run(outcomes, "first", call)
        issuer.wait_for_requests(1)
        second = _run(outcomes, "second", call)
        first.join(20)
        second.join(20)

        assert issuer.received == [FIRST_REFRESH, REFRESH_PREFIX + "1"]
        assert issuer.state.family_revoked is False
        for key in ("first", "second"):
            assert_reason(outcomes[key], None, short=SHORT)
        bearers = sorted(headers["authorization"] for _p, _b, headers in j.posted())
        assert bearers == ["Bearer " + ACCESS_PREFIX + "1", "Bearer " + ACCESS_PREFIX + "2"]
        assert local_refresh(home) == issuer.current == REFRESH_PREFIX + "2"


def test_a_short_link_racing_the_mint_sends_a_different_refresh_token(
    tmp_path: Path,
) -> None:
    require_short_link_port()
    with MintingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_delay = 0.5
        outcomes: dict[str, object] = {}
        minting = _run(outcomes, "mint", lambda: mint(home, issuer=issuer.issuer, keys=issuer.keys()))
        issuer.wait_for_requests(1)
        shortening = _run(
            outcomes, "short", lambda: short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)
        )
        minting.join(20)
        shortening.join(20)

        assert issuer.received == [FIRST_REFRESH, REFRESH_PREFIX + "1"]
        assert issuer.state.family_revoked is False
        proof = outcomes["mint"]
        assert not isinstance(proof, Exception), repr(proof)
        assert proof.principal.uid == UID
        assert_reason(outcomes["short"], None, short=SHORT)
        assert [h["authorization"] for _p, _b, h in j.posted()] == ["Bearer " + ACCESS_PREFIX + "2"]
        assert local_refresh(home) == issuer.current == REFRESH_PREFIX + "2"


def _assert_no_replay_after(issuer: MintingIssuer, home: Path, j: JServer) -> None:
    first = short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)
    assert issuer.received == [FIRST_REFRESH]
    second = short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)

    assert issuer.received == [FIRST_REFRESH]
    assert issuer.state.family_revoked is False
    assert j.posted() == []
    assert local_refresh(home) == FIRST_REFRESH
    assert_reason(second, "SHORT_LINK_RELOGIN_REQUIRED")
    assert_reason(first, "SHORT_LINK_RELOGIN_REQUIRED")


def test_kp271_a_lost_token_answer_is_relogin_at_once_and_never_replayed(
    tmp_path: Path,
) -> None:
    with MintingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.drop_responses = 1
        _assert_no_replay_after(issuer, home, j)


def test_kp271_a_token_5xx_is_relogin_at_once_and_never_replayed(tmp_path: Path) -> None:
    with MintingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_status_override = 502
        _assert_no_replay_after(issuer, home, j)


def test_kp273_a_token_redirect_is_not_followed_and_is_relogin(tmp_path: Path) -> None:
    with RedirectingIssuer(redirect_discovery=False) as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        first = short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)
        posts = issuer.posts()
        second = short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)

        assert posts == ["POST /token"]
        assert issuer.posts() == posts
        assert issuer.followed() == []
        assert j.posted() == []
        assert local_refresh(home) == FIRST_REFRESH
        assert_reason(second, "SHORT_LINK_RELOGIN_REQUIRED")
        assert_reason(first, "SHORT_LINK_RELOGIN_REQUIRED")


def test_a_discovery_redirect_is_issuer_unavailable_and_sends_no_token(
    tmp_path: Path,
) -> None:
    with RedirectingIssuer(redirect_discovery=True) as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        before = login_path(home).read_bytes()
        outcome = short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)

        assert "GET /.well-known/openid-configuration" in issuer.hits
        assert login_path(home).read_bytes() == before
        assert issuer.posts() == []
        assert issuer.followed() == []
        assert j.posted() == []
        assert_reason(outcome, "SHORT_LINK_ISSUER_UNAVAILABLE")


def test_a_discovery_failure_is_issuer_unavailable_and_the_next_attempt_refreshes(
    tmp_path: Path,
) -> None:
    with MintingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.discovery_down = True
        first = short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)
        assert issuer.received == []
        assert j.posted() == []
        issuer.state.discovery_down = False
        second = short_link(home, issuer=issuer.issuer, endpoint=j.endpoint)

        assert issuer.received == [FIRST_REFRESH]
        assert_reason(second, None, short=SHORT)
        assert_reason(first, "SHORT_LINK_ISSUER_UNAVAILABLE")


def test_an_unreachable_issuer_is_issuer_unavailable(tmp_path: Path) -> None:
    with JServer() as j:
        home = seed_home(tmp_path, UNREACHABLE)
        outcome = short_link(home, issuer=UNREACHABLE, endpoint=j.endpoint)

        assert j.posted() == []
        assert local_refresh(home) == FIRST_REFRESH
        assert_reason(outcome, "SHORT_LINK_ISSUER_UNAVAILABLE")


def test_a_busy_identity_lock_sends_nothing(tmp_path: Path) -> None:
    with MintingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        with ThreadLockHolder(home):
            outcome = short_link(
                home,
                issuer=issuer.issuer,
                endpoint=j.endpoint,
                display_timeout=5.0,
                refresh_timeout=0.5,
            )

        assert issuer.received == []
        assert j.posted() == []
        assert local_refresh(home) == FIRST_REFRESH
        assert_reason(outcome, "SHORT_LINK_IDENTITY_BUSY")
