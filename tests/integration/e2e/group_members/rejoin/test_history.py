"""Delayed replication can append the new post but cannot excuse an older membership's data."""

from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


PRODUCT = Path(__file__).resolve().parents[5] / "contract/e2e/product"
MARKERS = ["first", "second", "third", "fourth", "fifth"]


@pytest.fixture
def rejoin(monkeypatch):
    monkeypatch.delitem(sys.modules, "group_members", raising=False)
    monkeypatch.syspath_prepend(str(PRODUCT.parent))
    monkeypatch.syspath_prepend(str(PRODUCT))
    return SimpleNamespace(**runpy.run_path(str(PRODUCT / "group_rejoin.py")))


def two_reads(read, ready, *, retry_refusals):
    assert retry_refusals is False
    for _ in range(2):
        value = read()
        if ready(value):
            return value
    raise TimeoutError("fixture read deadline")


def test_waits_for_the_last_post_to_reach_the_members_history(rejoin):
    group = Mock()
    group.history.side_effect = [["fourth"], ["fourth", "fifth"]]
    rejoin._check_member_history(group, MARKERS, two_reads)
    assert [call.args for call in group.history.call_args_list] == [(1,), (1,)]


@pytest.mark.parametrize("observed", [
    ["first", "fourth"], ["second", "fourth"], ["third", "fourth"],
    ["fourth", "fourth"], ["fifth", "fourth"], ["fourth", "fifth", "fifth"],
    ["fourth", "modified fifth"], ["fifth"], [],
])
def test_invalid_history_cannot_be_hidden_by_a_later_refresh(rejoin, observed):
    group = Mock()
    group.history.side_effect = [observed, ["fourth", "fifth"]]
    with pytest.raises(AssertionError):
        rejoin._check_member_history(group, MARKERS, two_reads)
    group.history.assert_called_once_with(1)


def test_a_post_missing_at_the_deadline_is_a_failed_check(rejoin):
    group = Mock()
    group.history.return_value = ["fourth"]
    with pytest.raises(AssertionError):
        rejoin._check_member_history(group, MARKERS, two_reads)
    assert group.history.call_count == 2

@pytest.mark.parametrize("position", [2, 4])
def test_waits_for_current_admission_without_exposing_older_posts(rejoin, position):
    group = Mock()
    group.history.side_effect = [[], [MARKERS[position - 1]]]
    rejoin._wait_admission_post(group, MARKERS, position, two_reads)
    assert [call.args for call in group.history.call_args_list] == [(1,), (1,)]


@pytest.mark.parametrize(("position", "observed"), [
    (2, ["first"]), (2, ["first", "second"]), (2, ["third"]), (4, ["second"]),
    (4, ["third"]), (4, ["modified first"]), (4, ["second", "fourth"]), (4, ["fourth", "fourth"]),
])
def test_first_read_cannot_leak_old_messages_even_if_the_next_read_is_clean(rejoin, position, observed):
    group = Mock()
    group.history.side_effect = [observed, [MARKERS[position - 1]]]
    with pytest.raises(AssertionError):
        rejoin._wait_admission_post(group, MARKERS, position, two_reads)
    group.history.assert_called_once_with(1)


def test_timing_out_without_the_new_admission_post_is_a_failure(rejoin):
    group = Mock()
    group.history.return_value = []
    with pytest.raises(AssertionError):
        rejoin._wait_admission_post(group, MARKERS, 4, two_reads)
    assert group.history.call_count == 2


def test_signal_waits_for_both_rosters_and_histories(rejoin, tmp_path):
    for name in ("observing", "held"):
        (tmp_path / name).touch()
    signal = tmp_path / "active.json"
    member = "user:member"
    people = [{"memberId": member, "joinedAtMs": 2}]
    base = {"account": member, "conversationId": "group", "organization": "org"}
    ended = dict(base, available=False, phase="left", joinId="old", version="one")
    fresh = dict(base, available=True, phase="rejoined", joinId="new", version="two")
    group = Mock(actors=["user:owner", member], key="group", org="org")
    group.expected.return_value = group.roster.return_value = [member]
    group.request.side_effect = [
        {"items": [ended]}, {"ok": True, "conversationId": "group", "entryId": "new", "members": people},
        {"items": [fresh]}, {"members": people}, {"members": people},
    ]

    def history(who):
        assert not signal.exists()
        return MARKERS[3:4] if who else MARKERS[:4]

    def wait(read, ready, **kwargs):
        value = read()
        assert ready(value)
        return value

    group.history.side_effect = history
    data = dict(folder=str(tmp_path), phase="left", markers=MARKERS, joinedAtMs=1, joinId="old", version="one")
    assert rejoin._transition(group, data, Mock(), wait) == {**fresh, "joinedAtMs": 2}
    assert signal.is_file() and group.history.call_count == 2


@pytest.mark.parametrize(("change", "expected"), [
    ({"regressed": True, "observed": False}, "FAIL"),
    ({"joinId": "old"}, "FAIL"),
    ({"version": "old"}, "FAIL"),
    ({"observed": False}, "BLOCKED"),
    ({"delivered": False, "cancelled": True}, "BLOCKED"),
    ({"view": False}, "FAIL"),
    ({"verifiedAfterSend": False}, "FAIL"),
    ({"messageExact": False}, "FAIL"),
    ({"sent": False}, "FAIL"),
    ({}, "PASS"),
])
def test_distinguishes_rollback_from_missing_evidence(rejoin, monkeypatch, tmp_path, change, expected):
    joined = {"joinId": "new", "version": "v2", "joinedAtMs": 2}
    proof = dict(joined, phase="left", delivered=True, observed=True, sent=True, view=True,
                 verifiedAfterSend=True, messageExact=True)
    proof.update(change)
    group = Mock(key="group")
    group.roster.return_value = group.expected.return_value = ["member"]
    group.request.return_value = {"members": []}
    scope = rejoin._round.__globals__
    monkeypatch.setitem(scope, "_transition", Mock(return_value=joined))
    monkeypatch.setitem(scope, "_membership", Mock(side_effect=[{"joinId": "old", "version": "v1"}, joined]))
    monkeypatch.setitem(scope, "_wait_admission_post", Mock())
    monkeypatch.setitem(scope, "_joined_at", Mock(return_value=1))
    monkeypatch.setitem(scope, "_check_markers", Mock())
    monkeypatch.setitem(scope, "_check_member_history", Mock())
    run = Mock(return_value={"rejoin": proof})
    result = rejoin._round(tmp_path, None, group, "left", run, lambda read, ready: read())
    assert result == (expected, False)


@pytest.mark.parametrize(("second", "expected"), [("observed", "PASS"), (None, "BLOCKED")])
def test_both_paths_need_independent_client_evidence_for_recovery(rejoin, monkeypatch, second, expected):
    rounds = Mock(side_effect=[("PASS", True), ("PASS", bool(second))])
    monkeypatch.setitem(rejoin.check_late_receipts.__globals__, "_round", rounds)
    results = {"G33": dict.fromkeys(("action", "outcome", "recovery"), "BLOCKED")}
    rejoin.check_late_receipts(None, None, results, make_group=Mock(), run_views=Mock(), await_result=Mock())
    assert results["G33"] == {"action": "PASS", "outcome": "PASS", "recovery": expected}


def test_termination_budget_keeps_the_first_observation(rejoin, monkeypatch):
    scope = rejoin.check_late_receipts.__globals__
    clock = Mock(return_value=0)
    monkeypatch.setitem(scope, "monotonic", clock)
    monkeypatch.setitem(scope, "DEADLINE", 800)

    def run(*args):
        clock.return_value = 765
        return "FAIL", False

    monkeypatch.setitem(scope, "_round", run)
    make_group = Mock()
    results = {"G33": dict.fromkeys(("action", "outcome", "recovery"), "BLOCKED")}
    rejoin.check_late_receipts(None, None, results, make_group=make_group, run_views=Mock(), await_result=Mock())
    assert results["G33"] == {"action": "FAIL", "outcome": "BLOCKED", "recovery": "FAIL"}
    make_group.assert_called_once()


def test_missing_admission_fields_do_not_drop_a_later_failure(rejoin, monkeypatch):
    rounds = Mock(side_effect=[KeyError("joinId"), ("FAIL", False)])
    monkeypatch.setitem(rejoin.check_late_receipts.__globals__, "_round", rounds)
    results = {"G33": dict.fromkeys(("action", "outcome", "recovery"), "BLOCKED")}
    rejoin.check_late_receipts(None, None, results, make_group=Mock(), run_views=Mock(), await_result=Mock())
    assert results["G33"] == {"action": "BLOCKED", "outcome": "FAIL", "recovery": "FAIL"}
