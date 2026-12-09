"""``IdentityCredentialService.revoke_refresh_token``: result mapping, intent, lock, leaks.

Decisions recorded here instead of inline:

* Interface (plan step 3, section 2):
  ``revoke_refresh_token(home, *, issuer, client_id, transport, timeout=3.0)
  -> str`` returning one of ``revoked``/``refused``/``unreachable``/
  ``skipped``; it never raises for an issuer outcome.
* Every mapping case asserts how many revocations the issuer saw: 0 for
  ``skipped`` and for a lock that could not be taken, 1 otherwise.
* The intent marker: after a revocation the stored refresh is never sent
  again, by the invite short link (``SHORT_LINK_RELOGIN_REQUIRED``; the CLI
  refresh it replaces is gone since step 5 L2) or by the mint
  (``NotLoggedIn``); ``test_fake_issuer_control`` shows that sending it would
  revoke the family.
* A lost refresh answer keeps the intent, so the short link already answers
  ``SHORT_LINK_RELOGIN_REQUIRED`` where the CLI refresh said
  ``ISSUER_UNREACHABLE``; the issuer's request log tells the cases apart.
* A refresh whose answer was lost leaves an intent naming the current token;
  a revocation after it is ``skipped`` and sends nothing (t1rd 2026-12-08).
* The lock held by another process (``ForeignLockHolder``) stands for the CLI
  holding it during a serving logout: the service waits at most ``timeout``,
  answers ``skipped`` (nothing was sent; t1rd 2026-12-08) and sends nothing.
  The lock held in this process stands for the bootstrap path, which passes
  ``lock_held=True`` (t257 2026-12-08), and must not deadlock; without
  ``lock_held`` a holder in another thread of this process is busy too, so the
  service answers ``skipped``.  ``is_held_in_process`` is per process, so the
  foreign holder is a child process, not a thread.
* No leak: the refresh value is absent from the return value and from every
  log record at DEBUG, for a success, a refusal and a server error.
"""

from __future__ import annotations

import logging
import socket
import threading
from pathlib import Path

import pytest

from .support import (
    CLIENT_ID,
    FIRST_REFRESH,
    REFRESH_PREFIX,
    ForeignLockHolder,
    RevokingIssuer,
    mint,
    org_errors,
    private_home,
    revoke,
    seed_home,
    short_link_refresh,
)


def test_success_is_revoked_with_the_rfc7009_form(tmp_path: Path) -> None:
    with RevokingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)

        result = revoke(home, issuer=issuer.issuer)

        assert result == "revoked"
        assert issuer.revoke_requests == [
            {
                "token": FIRST_REFRESH,
                "token_type_hint": "refresh_token",
                "client_id": CLIENT_ID,
            }
        ]
        assert issuer.family_revoked is False


@pytest.mark.parametrize("status", [400, 401])
def test_a_first_refusal_is_refused(tmp_path: Path, status: int) -> None:
    with RevokingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.revoke_status_override = status

        assert revoke(home, issuer=issuer.issuer) == "refused"
        assert issuer.revoke_count == 1
        assert issuer.family_revoked is False


@pytest.mark.parametrize("status", [500, 503])
def test_a_server_error_is_unreachable(tmp_path: Path, status: int) -> None:
    with RevokingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.revoke_status_override = status

        assert revoke(home, issuer=issuer.issuer) == "unreachable"
        assert issuer.revoke_count == 1


def test_a_timeout_is_unreachable(tmp_path: Path) -> None:
    with RevokingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.revoke_delay = 4.0

        assert revoke(home, issuer=issuer.issuer, timeout=1.0) == "unreachable"
        assert issuer.revoke_count == 1


def test_a_redirect_is_unreachable_and_never_followed(tmp_path: Path) -> None:
    with RevokingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.revoke_redirect = True

        assert revoke(home, issuer=issuer.issuer) == "unreachable"
        assert issuer.revoke_count == 1
        assert issuer.redirect_hits == 0


def test_an_unreachable_issuer_is_unreachable(tmp_path: Path) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed = f"http://127.0.0.1:{probe.getsockname()[1]}"
    home = seed_home(tmp_path, closed)

    assert revoke(home, issuer=closed, timeout=2.0) == "unreachable"


def test_discovery_without_a_revocation_endpoint_is_skipped(tmp_path: Path) -> None:
    with RevokingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.discovery_revocation = "missing"

        assert revoke(home, issuer=issuer.issuer) == "skipped"
        assert issuer.revoke_count == 0


def test_a_foreign_origin_revocation_endpoint_is_skipped(tmp_path: Path) -> None:
    with RevokingIssuer() as issuer, RevokingIssuer() as foreign:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.discovery_revocation = foreign.revocation_endpoint

        assert revoke(home, issuer=issuer.issuer) == "skipped"
        assert issuer.revoke_count == 0
        assert foreign.revoke_count == 0


def test_no_credential_is_skipped(tmp_path: Path) -> None:
    with RevokingIssuer() as issuer:
        home = private_home(tmp_path)

        assert revoke(home, issuer=issuer.issuer) == "skipped"
        assert issuer.revoke_count == 0


def test_after_revocation_the_short_link_sends_nothing(tmp_path: Path) -> None:
    with RevokingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        assert revoke(home, issuer=issuer.issuer) == "revoked"

        refused = short_link_refresh(issuer, home)

        assert refused.reason == "SHORT_LINK_RELOGIN_REQUIRED"
        assert issuer.refresh_requests == []
        assert issuer.family_revoked is False
        assert issuer.revoke_count == 1


def test_after_revocation_the_mint_sends_nothing(tmp_path: Path) -> None:
    org = org_errors()
    with RevokingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        assert revoke(home, issuer=issuer.issuer) == "revoked"

        with pytest.raises(org.NotLoggedIn):
            mint(home, issuer=issuer.issuer)

        assert issuer.refresh_requests == []
        assert issuer.family_revoked is False


def test_after_revocation_a_second_revocation_sends_nothing(tmp_path: Path) -> None:
    with RevokingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        assert revoke(home, issuer=issuer.issuer) == "revoked"

        assert revoke(home, issuer=issuer.issuer) == "skipped"
        assert issuer.revoke_count == 1
        assert issuer.family_revoked is False


def test_a_pending_refresh_intent_on_the_current_token_is_skipped(
    tmp_path: Path,
) -> None:
    with RevokingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_drop_responses = 1
        lost = short_link_refresh(issuer, home)
        assert lost.reason == "SHORT_LINK_RELOGIN_REQUIRED"
        assert issuer.refresh_requests == [FIRST_REFRESH]

        assert revoke(home, issuer=issuer.issuer) == "skipped"
        assert issuer.revoke_count == 0
        assert issuer.family_revoked is False


def test_a_lock_held_by_another_process_is_skipped_without_sending(
    tmp_path: Path,
) -> None:
    with RevokingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        outcome: dict[str, object] = {}

        def run() -> None:
            try:
                outcome["result"] = revoke(home, issuer=issuer.issuer, timeout=0.5)
            except Exception as error:
                outcome["result"] = error

        with ForeignLockHolder(home):
            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            worker.join(10)
            assert not worker.is_alive(), "revocation deadlocked on the identity lock"

        assert outcome["result"] == "skipped"
        assert issuer.revoke_count == 0


def test_a_lock_held_by_another_thread_is_skipped_without_sending(
    tmp_path: Path,
) -> None:
    from mobe.identity import IdentityTransactionLock

    with RevokingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        held = threading.Event()
        release = threading.Event()

        def hold() -> None:
            with IdentityTransactionLock.acquire(home):
                held.set()
                release.wait(10)

        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        assert held.wait(10)
        try:
            assert revoke(home, issuer=issuer.issuer, timeout=0.5) == "skipped"
        finally:
            release.set()
            holder.join(10)

        assert issuer.revoke_count == 0


def test_lock_held_without_the_lock_is_skipped_without_sending(tmp_path: Path) -> None:
    with RevokingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)

        assert revoke(home, issuer=issuer.issuer, lock_held=True) == "skipped"
        assert issuer.revoke_count == 0


def test_a_lock_held_in_this_process_revokes_without_deadlock(tmp_path: Path) -> None:
    from mobe.identity import IdentityTransactionLock

    with RevokingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        outcome: dict[str, object] = {}

        def run() -> None:
            try:
                with IdentityTransactionLock.acquire(home):
                    outcome["result"] = revoke(
                        home, issuer=issuer.issuer, lock_held=True
                    )
            except Exception as error:
                outcome["result"] = error

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(10)
        assert not worker.is_alive(), "revocation deadlocked under the bootstrap lock"

        assert outcome["result"] == "revoked"
        assert issuer.revoke_count == 1


@pytest.mark.parametrize("status", [None, 400, 500])
def test_nothing_leaks_the_refresh_token(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, status: int | None
) -> None:
    with RevokingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.revoke_status_override = status
        caplog.set_level(logging.DEBUG)

        try:
            result: object = revoke(home, issuer=issuer.issuer)
        except Exception as error:
            result = error

        assert isinstance(result, str), repr(result)
        assert result in {"revoked", "refused", "unreachable"}
        assert issuer.revoke_count == 1
        for secret in issuer.secrets():
            assert secret not in repr(result)
            assert secret not in caplog.text
        assert REFRESH_PREFIX not in caplog.text
