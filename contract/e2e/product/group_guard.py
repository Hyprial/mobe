"""G09. A valid account on the disposable issuer must not gain a seat by being named."""

import re
import secrets
from urllib.parse import quote
from uuid import uuid4


def register_outsider(issuer) -> str:
    from _signin_stand_in import Account, Issuer

    if not isinstance(issuer, Issuer) or issuer.origin or len(issuer.accounts) != 2:
        raise ValueError("expected the unstarted two-account sign-in fixture")
    uid = str(uuid4())
    user = Account(uid, f"{uid}@example.invalid", secrets.token_urlsafe(24), "standin-" + secrets.token_hex(8))
    issuer.accounts = (*issuer.accounts, user)
    return "user:" + user.username


def _snapshot(group):
    for who in (0, 1):
        detail = group.request(who, "get")
        assert detail["self"] == group.actors[who]
        assert detail["canManageMembers"] is (who == 0)
        assert sorted(row["memberId"] for row in detail["members"]) == sorted(group.expected(True))
    history = group.request(0, "history", limit=100)
    assert history["recordAvailable"] is True and history["pageCompleteness"] == "complete"
    assert history["nextCursor"] is None and history["entries"]
    return history["entries"]


def check_outsider(group, outsider: str) -> None:
    assert re.fullmatch(r"user:[a-z0-9-]+", outsider) and outsider not in group.actors
    before = _snapshot(group)
    reference = f"org/{quote(group.org, safe='')}/{outsider}"
    group.refuse_change(0, "add", "UNSUPPORTED_TARGET", member=reference)
    assert _snapshot(group) == before
