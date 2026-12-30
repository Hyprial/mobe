"""The G09 outsider must be an isolated account with no organization admission."""

from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest


E2E = Path(__file__).resolve().parents[5] / "contract/e2e"


@pytest.fixture
def guard(monkeypatch):
    monkeypatch.syspath_prepend(str(E2E))
    return SimpleNamespace(**runpy.run_path(str(E2E / "product/group_guard.py")))


def test_registers_a_distinct_account_before_the_isolated_server_starts(guard):
    signin = runpy.run_path(str(E2E / "run-with-signin-stand-in.py"))
    issuer = signin["stand_in"]()
    original = issuer.accounts
    outsider = guard.register_outsider(issuer)
    assert issuer.accounts[:2] == original and len(issuer.accounts) == 3
    assert outsider == "user:" + issuer.accounts[2].username
    assert len({account.username for account in issuer.accounts}) == 3
    assert len({account.uid for account in issuer.accounts}) == 3
    with pytest.raises(ValueError):
        guard.register_outsider(issuer)


class Group:
    actors = ["user:owner", "user:member"]
    org = "group-desk"

    def __init__(self, fault=None):
        self.fault = fault
        self.calls = []

    def expected(self, joined):
        assert joined
        return ["agent", *self.actors]

    def request(self, who, method, **params):
        if method == "get":
            members = self.expected(True)
            if self.calls and self.fault == ("roster", who):
                members.append("user:guest")
            return {"canManageMembers": who == 0, "self": self.actors[who],
                    "members": [{"memberId": member} for member in members]}
        assert who == 0 and method == "history" and params == {"limit": 100}
        entries = [{"messageId": "added"}]
        if self.calls and self.fault == "history":
            entries.append({"messageId": "unexpected"})
        return {"recordAvailable": True, "pageCompleteness": "complete", "entries": entries,
                "nextCursor": "more" if self.fault == "incomplete" else None}

    def refuse_change(self, who, action, code, *, member):
        self.calls.append((who, action, code, member))
        if self.fault == "accepted":
            raise AssertionError("unexpected membership change")


def test_only_the_organization_owner_submits_the_exact_outside_account(guard):
    group = Group()
    guard.check_outsider(group, "user:guest")
    assert group.calls == [(0, "add", "UNSUPPORTED_TARGET", "org/group-desk/user:guest")]


@pytest.mark.parametrize("fault", ["accepted", "history", "incomplete", ("roster", 0), ("roster", 1)])
def test_rejected_write_alone_does_not_prove_unchanged_membership(guard, fault):
    with pytest.raises(AssertionError):
        guard.check_outsider(Group(fault), "user:guest")


@pytest.mark.parametrize("account", ["user:member", "user:owner", "guest", "user:guest/agent"])
def test_existing_members_and_malformed_inputs_are_not_negative_controls(guard, account):
    group = Group()
    with pytest.raises(AssertionError):
        guard.check_outsider(group, account)
    assert not group.calls
