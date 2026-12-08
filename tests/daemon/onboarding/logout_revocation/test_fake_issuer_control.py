"""Positive controls for ``RevokingIssuer``; these pass without any implementation.

Decisions recorded here instead of inline:

* They prove the red cases fail for want of an implementation, not because the
  fake is wrong: a second revocation is refused and revokes the family, and a
  refresh with a revoked token is ``invalid_grant`` and revokes the family.
  The second control gives the "refresh count = 0, no family revocation"
  assertions of the intent tests their discriminating power.
* The direct POSTs use ``urllib`` against the fake only; no product code.
* Every red case dies before the revocation endpoint is reached, so the
  helpers the red cases rely on are proved here: the child-process lock holder
  really blocks this process, the redirect counter counts a followed 302 (so
  the service test's ``redirect_hits == 0`` can discriminate), and the
  ``on_revoke`` hook runs once per revocation request.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from mobe.core.app.login.flow import LoginError

from .support import (
    CLIENT_ID,
    FIRST_REFRESH,
    ForeignLockHolder,
    RevokingIssuer,
    cli_refresh,
    seed_home,
)


def _post(url: str, form: dict[str, str]) -> tuple[int, object]:
    data = urllib.parse.urlencode(form).encode()
    request = urllib.request.Request(url, data=data, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=5) as answer:
            return answer.status, json.loads(answer.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


def _revoke_form(token: str) -> dict[str, str]:
    return {"token": token, "token_type_hint": "refresh_token", "client_id": CLIENT_ID}


def test_second_revocation_is_refused_and_revokes_the_family() -> None:
    with RevokingIssuer() as issuer:
        first = _post(issuer.revocation_endpoint, _revoke_form(FIRST_REFRESH))
        assert first[0] == 200
        assert issuer.family_revoked is False

        second = _post(issuer.revocation_endpoint, _revoke_form(FIRST_REFRESH))

        assert second[0] == 400
        assert issuer.family_revoked is True
        assert issuer.revoke_count == 2
        assert issuer.revoke_requests[0] == _revoke_form(FIRST_REFRESH)


def test_refresh_with_a_revoked_token_is_invalid_grant_and_revokes_the_family(
    tmp_path: Path,
) -> None:
    with RevokingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        assert _post(issuer.revocation_endpoint, _revoke_form(FIRST_REFRESH))[0] == 200

        with pytest.raises(LoginError) as refused:
            cli_refresh(issuer, home)

        assert refused.value.code == "REFRESH_FAILED"
        assert issuer.refresh_requests == [FIRST_REFRESH]
        assert issuer.family_revoked is True


def test_first_refusal_override_does_not_revoke_the_family() -> None:
    with RevokingIssuer() as issuer:
        issuer.state.revoke_status_override = 401
        assert _post(issuer.revocation_endpoint, _revoke_form(FIRST_REFRESH))[0] == 401
        assert issuer.family_revoked is False
        assert issuer.revoke_count == 1


def test_discovery_publishes_the_configured_revocation_endpoint() -> None:
    with RevokingIssuer() as issuer, RevokingIssuer() as other:
        url = issuer.issuer + "/.well-known/openid-configuration"

        def document() -> dict:
            with urllib.request.urlopen(url, timeout=5) as answer:
                return json.loads(answer.read())

        assert document()["revocation_endpoint"] == issuer.revocation_endpoint
        issuer.state.discovery_revocation = "missing"
        assert "revocation_endpoint" not in document()
        issuer.state.discovery_revocation = other.revocation_endpoint
        assert document()["revocation_endpoint"] == other.revocation_endpoint


def test_foreign_lock_holder_blocks_this_process(tmp_path: Path) -> None:
    from mobe.identity import IdentityTransactionBusy, IdentityTransactionLock

    home = seed_home(tmp_path, "http://127.0.0.1:9")
    with ForeignLockHolder(home):
        assert IdentityTransactionLock.is_held_in_process(home) is False
        with pytest.raises(IdentityTransactionBusy):
            IdentityTransactionLock.acquire(home, timeout=0.2)
    IdentityTransactionLock.acquire(home, timeout=5).close()


def test_redirect_counter_counts_a_followed_redirect() -> None:
    with RevokingIssuer() as issuer:
        issuer.state.revoke_redirect = True
        status, _body = _post(issuer.revocation_endpoint, _revoke_form(FIRST_REFRESH))
        assert status == 200
        assert issuer.redirect_hits == 1
        assert issuer.revoke_count == 1


def test_on_revoke_hook_runs_once_per_revocation() -> None:
    with RevokingIssuer() as issuer:
        seen: list[int] = []
        issuer.state.on_revoke = lambda: seen.append(1)
        assert _post(issuer.revocation_endpoint, _revoke_form(FIRST_REFRESH))[0] == 200
        assert seen == [1]
