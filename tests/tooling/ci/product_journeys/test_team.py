"""Checks for identity, routing and incomplete evidence in the three-person product scenario."""

import importlib
from pathlib import Path

import pytest


@pytest.fixture
def team(monkeypatch):
    e2e = Path(__file__).resolve().parents[4] / "contract/e2e"
    monkeypatch.syspath_prepend(str(e2e))
    monkeypatch.syspath_prepend(str(e2e / "product"))
    return importlib.import_module("team")


def test_only_the_expected_parent_sender_and_group_are_accepted(team):
    row = {
        "messageId": "answer", "conversationId": "group", "from": "agent", "message": "source",
        "replyTo": {"messageId": "original"},
    }

    def check(rows):
        team.verify_entry(rows, "group", "answer", "agent", "source", parent="original")

    check([row])
    for wrong in [
        [], [row, row], [{**row, "replyTo": {"messageId": "other"}}], [{**row, "replyTo": None}],
        [{**row, "from": "other"}], [{**row, "conversationId": "elsewhere"}], [{**row, "message": "other"}],
    ]:
        with pytest.raises(AssertionError):
            check(wrong)


def test_rejoined_membership_needs_the_new_group_entry_and_active_access(team):
    import shared_feed

    context = {"from": "user:participant", "conversationId": "group"}
    active = {"organization": team.ORG, "conversationId": "group", "account": context["from"],
              "phase": "rejoined", "joinId": "new", "available": True}
    assert shared_feed.matches_admission([active], context, "new", "rejoined")
    for edit in ({"joinId": "old"}, {"phase": "member"}, {"available": False}, {"conversationId": "other"}):
        assert not shared_feed.matches_admission([{**active, **edit}], context, "new", "rejoined")


def test_one_phone_binding_does_not_prove_a_handset_used_the_same_batch(team):
    from types import SimpleNamespace
    for rows, expected in [([], set()), ([{"status": "ACTIVE", "bindingId": "m"}], {"m"}),
                           ([{"status": "REVOKED", "bindingId": "m"}], set())]:
        device = SimpleNamespace(request=lambda method, args, r=rows: {"bindings": r})
        assert team.active_bindings(device) == expected
        team.phone_precondition(device)
        checks = team.desktop_verdict(dict.fromkeys(team.CHECKS, "PASS"))
        assert checks["section-2"] == checks["section-7"] == "BLOCKED"


@pytest.mark.parametrize("completed", [None, "action", "outcome", "recovery"])
def test_no_phone_or_session_preflight_can_make_team_pass(team, completed):
    checks = dict.fromkeys(team.CHECKS, "BLOCKED")
    if completed:
        checks[completed] = "PASS"
    team.desktop_verdict(checks)
    assert checks["section-2"] == checks["section-7"] == "BLOCKED"


@pytest.mark.parametrize("failed", ["action", "outcome", "recovery"])
def test_a_product_failure_survives_the_missing_phone_result(team, failed):
    checks = dict.fromkeys(team.CHECKS, "PASS")
    checks[failed] = "FAIL"
    team.desktop_verdict(checks)
    assert checks[failed] == "FAIL"
    assert checks["section-7"] != "PASS"
