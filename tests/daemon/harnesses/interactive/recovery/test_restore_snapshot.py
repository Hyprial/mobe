"""Snapshots cannot transfer terminal ownership between members or roles."""

import pytest

from mobe.core.runtime.harness.terminal.recovery import (
    MemberTerminalKey, ObservedTerminal, RestoreDecision, TerminalEvidence, reconcile_snapshot,
)

EDITOR = MemberTerminalKey("agent-1", "editor", "tui")


def observed(ref, evidence, key=EDITOR):
    return ObservedTerminal(key, ref, evidence)


@pytest.mark.parametrize("other", [
    MemberTerminalKey("agent-2", "editor", "tui"),
    MemberTerminalKey("agent-1", "author", "tui"),
    MemberTerminalKey("agent-1", "editor", "service"),
])
def test_foreign_live_terminal_is_never_adopted(other):
    snapshot = (observed("foreign", TerminalEvidence.LIVE, other),)
    assert reconcile_snapshot(EDITOR, "running", snapshot) == RestoreDecision("relaunch")


@pytest.mark.parametrize("reversed_order", [False, True])
def test_live_replacement_wins_over_a_retired_record(reversed_order):
    rows = [observed("old", TerminalEvidence.PROGRAM_ENDED), observed("new", TerminalEvidence.LIVE)]
    if reversed_order:
        rows.reverse()
    assert reconcile_snapshot(EDITOR, "running", rows) == RestoreDecision("adopt", "new")


@pytest.mark.parametrize("first", [TerminalEvidence.PROGRAM_ENDED, TerminalEvidence.HOST_LOST])
@pytest.mark.parametrize("second", [TerminalEvidence.PROGRAM_ENDED, TerminalEvidence.HOST_LOST])
def test_several_dead_records_say_that_nothing_runs(first, second):
    rows = (observed("one", first), observed("two", second))
    assert reconcile_snapshot(EDITOR, "running", rows) == RestoreDecision("relaunch")
    assert reconcile_snapshot(EDITOR, "running", (*rows, observed("three", first))) == RestoreDecision("relaunch")


@pytest.mark.parametrize("dead", [TerminalEvidence.PROGRAM_ENDED, TerminalEvidence.HOST_LOST])
@pytest.mark.parametrize(("other", "decision"), [
    (TerminalEvidence.LIVE, RestoreDecision("adopt", "other")), (TerminalEvidence.UNKNOWN, RestoreDecision("defer")),
])
def test_one_record_that_is_not_dead_decides(dead, other, decision):
    rows = (observed("one", dead), observed("two", dead), observed("other", other))
    assert reconcile_snapshot(EDITOR, "running", rows) == decision


@pytest.mark.parametrize("evidence", [TerminalEvidence.LIVE, TerminalEvidence.UNKNOWN])
def test_ambiguous_generations_cannot_be_resolved_by_snapshot_order(evidence):
    rows = (observed("one", evidence), observed("two", evidence))
    assert reconcile_snapshot(EDITOR, "running", rows) == RestoreDecision("defer")


def test_unknown_record_beside_a_live_one_requires_a_new_snapshot():
    rows = (observed("old", TerminalEvidence.UNKNOWN), observed("live", TerminalEvidence.LIVE))
    assert reconcile_snapshot(EDITOR, "running", rows) == RestoreDecision("defer")


def test_absence_cannot_be_attached_to_an_observed_terminal():
    with pytest.raises(ValueError):
        observed("one", TerminalEvidence.ABSENT)


def test_unavailable_view_is_not_proof_of_absence():
    assert reconcile_snapshot(EDITOR, "running", None) == RestoreDecision("defer")
    assert reconcile_snapshot(EDITOR, "running", ()) == RestoreDecision("relaunch")


@pytest.mark.parametrize(("status", "evidence", "action", "target"), [
    ("running", TerminalEvidence.PROGRAM_ENDED, "retain-stopped", "one"),
    ("running", TerminalEvidence.HOST_LOST, "relaunch", "one"),
    ("running", TerminalEvidence.UNKNOWN, "defer", None),
    ("stopped", TerminalEvidence.LIVE, "hold", None),
    ("failed", TerminalEvidence.HOST_LOST, "hold", None),
    (None, TerminalEvidence.LIVE, "hold", None),
])
def test_action_identifies_only_the_selected_terminal(status, evidence, action, target):
    rows = (observed("one", evidence),)
    assert reconcile_snapshot(EDITOR, status, rows) == RestoreDecision(action, target)
