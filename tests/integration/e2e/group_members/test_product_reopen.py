"""Exercise failure attribution without any real daemon, network or user data."""

import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def adapter(monkeypatch):
    root = Path(__file__).resolve().parents[4] / "contract/e2e"
    monkeypatch.syspath_prepend(str(root))
    spec = importlib.util.spec_from_file_location("group_product", root / "product/group_members.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_history(adapter, monkeypatch, stage, codes):
    results = {code: dict.fromkeys(parts, "BLOCKED") for code, parts in codes.items()}
    member = Mock()
    data = ([Mock(), member], ["owner", "member"], "org", "agent")

    def make_group(data, key):
        group = Mock(nodes=data[0])
        markers = [key + str(number) for number in range(1, 5)]
        group.listed.return_value = True
        group.history.side_effect = [[markers[1]], [markers[3]], markers]
        group.hidden.side_effect = [True, stage != "restart"]
        if stage == "send":
            group.refuse_post.side_effect = AssertionError("accepted after restart")
        if stage == "rejoin":
            group.add.side_effect = [None, AssertionError("rejoin failed")]
        return group

    monkeypatch.setattr(adapter, "Group", make_group)
    monkeypatch.setattr(adapter, "create_group", lambda data, title: title)
    monkeypatch.setattr(adapter, "daemon_request", lambda *args: {"orgs": ["org"]})
    adapter.exercise(None, data, results)
    assert member.start.call_count == 2
    return results


REOPEN = ("action", "outcome", "recovery", "leave", "remove", "reopen")
HISTORY = ("action", "outcome", "recovery", "leave", "remove", "rejoin", "loss-of-org")


@pytest.mark.parametrize("stage", ["restart", "send"])
@pytest.mark.parametrize("both", [False, True])
def test_restart_failure_belongs_to_reopen_even_when_selected_alone(adapter, monkeypatch, stage, both):
    codes = {"F29.02": REOPEN}
    if both:
        codes["G22"] = HISTORY
    observations = run_history(adapter, monkeypatch, stage, codes)
    assert observations["F29.02"]["remove"] == observations["F29.02"]["leave"] == "FAIL"
    assert observations["F29.02"]["reopen"] == "FAIL"
    if both:
        assert observations["G22"]["rejoin"] == "BLOCKED"


def test_rejoin_failure_does_not_erase_restart_evidence(adapter, monkeypatch):
    results = run_history(adapter, monkeypatch, "rejoin", {"G22": HISTORY, "F29.02": REOPEN})
    assert results["G22"]["rejoin"] == "FAIL"
    assert results["F29.02"]["remove"] == results["F29.02"]["leave"] == "PASS"
    assert results["F29.02"]["reopen"] == "PASS"
    assert results["F29.02"]["outcome"] == "BLOCKED"


@pytest.mark.parametrize("fault", ["missing", "same", "owner", "member", None])
def test_creation_checks_both_rosters_without_affecting_the_other_group(adapter, monkeypatch, fault):
    group = adapter.Group((["owner", "member"], ["a", "b"], "org", "agent"), "existing")
    report = {"checks": {"G01": {"outcome": "PASS"}}, "writes": ["add", "remove"]}
    if fault != "missing":
        report["createdGroup"] = "existing" if fault == "same" else "new"
    monkeypatch.setattr(group, "roster", lambda who: group.expected(False))
    monkeypatch.setattr(group, "history", lambda who: [])
    checked = []

    def roster(self, who):
        assert self.key == "new"
        checked.append(self.nodes[who])
        return self.actors[:1] if self.nodes[who] == fault else self.actors

    def read_once(read, matches):
        assert matches(read())

    monkeypatch.setattr(adapter.Group, "roster", roster)
    monkeypatch.setattr(adapter, "await_result", read_once)
    results = {"G01": {"outcome": "BLOCKED"}, "G21": {"outcome": "BLOCKED"}}
    adapter.readback(group, report, results)
    assert results["G21"]["outcome"] == "PASS"
    assert results["G01"]["outcome"] == ("FAIL" if fault else "PASS")
    if not fault:
        assert checked == ["owner", "member"]


@pytest.mark.parametrize(("writes", "browser", "roster", "expected"), [
    ([], "PASS", "unavailable", "BLOCKED"),
    (["add"], "PASS", "unavailable", "FAIL"),
    ([], "FAIL", "unavailable", "FAIL"),
    ([], "PASS", "changed", "FAIL"),
    ([], "PASS", "same", "PASS"),
    ([], "BLOCKED", "same", "BLOCKED"),
])
def test_selection_requires_zero_writes_and_an_unchanged_roster(adapter, monkeypatch, writes, browser, roster, expected):
    data = (["owner", "member"], ["a", "b"], "org", "agent")
    group = adapter.Group(data, "selection")
    if roster == "unavailable":
        group.roster = Mock(side_effect=adapter.RequestPortError(adapter.ipc_errors.SERVICE_UNAVAILABLE, "offline"))
    else:
        group.roster = Mock(return_value=group.expected(roster == "changed"))
    monkeypatch.setattr(adapter, "Group", lambda *_: group)
    monkeypatch.setattr(adapter, "create_group", lambda *_: group.key)
    monkeypatch.setattr(adapter, "daemon_request", Mock())
    report = {"checks": {"G04": {"action": "PASS", "outcome": "PASS", "recovery": browser}}, "writes": writes}
    monkeypatch.setattr(adapter, "run_views", Mock(return_value=report))
    results = {"G04": dict.fromkeys(("action", "outcome", "recovery"), "BLOCKED")}
    adapter.exercise(None, data, results)
    assert results["G04"] == {"action": "PASS", "outcome": "PASS", "recovery": expected}
    if writes:
        group.roster.assert_not_called()


@pytest.mark.parametrize("both", [False, True])
def test_first_open_failure_belongs_to_new_member_even_when_selected_alone(adapter, both):
    report = {"checks": {"G06": {"outcome": "FAIL"}, "G08": {"action": "PASS"}}, "writes": ["add"]}
    results = {"G08": dict.fromkeys(("action", "outcome", "recovery"), "BLOCKED")}
    if both:
        results["G06"] = {"outcome": "BLOCKED"}
    adapter.readback(Mock(), report, results)
    assert results["G08"] == {"action": "PASS", "outcome": "FAIL", "recovery": "BLOCKED"}
    if both:
        assert results["G06"]["outcome"] == "FAIL"


@pytest.mark.parametrize(("stage", "transient"), [
    ("stop", False), ("wait_stopped", False), ("start", False), ("stop", True), ("start", True),
])
def test_daemon_command_failure_belongs_to_restart(adapter, monkeypatch, stage, transient):
    group = Mock(nodes=[Mock(), Mock()])
    failure = (
        adapter.ipc_errors.DaemonRestoringError("restoring") if transient
        else adapter.subprocess.TimeoutExpired("isolated", 1)
    )
    getattr(group.nodes[1], stage).side_effect = failure
    monkeypatch.setattr(adapter, "check_departure", lambda data, kind: (group, []))
    results = {"F29.02": dict.fromkeys(REOPEN, "BLOCKED")}
    adapter.exercise(None, None, results)
    assert [results["F29.02"][part] for part in ("remove", "leave", "reopen")] == ["FAIL"] * 3


@pytest.mark.parametrize(("visible", "verdict"), [
    (None, "BLOCKED"), (False, "PASS"), (True, "FAIL"),
])
def test_reopen_requires_a_complete_directory(adapter, monkeypatch, visible, verdict):
    group = adapter.Group(([Mock(), Mock()], ["a", "b"], "org", "agent"), "original")
    monkeypatch.setattr(adapter, "check_departure", lambda data, kind: (group, []))
    monkeypatch.setattr(adapter, "check_rejoin", Mock(side_effect=AssertionError("stop after reopen")))
    monkeypatch.setattr(adapter, "daemon_request", lambda *args: {"orgs": ["org"]})
    denied = adapter.RequestPortError(adapter.ipc_errors.CONVERSATION_NOT_MEMBER, "removed")
    monkeypatch.setattr(group, "history", Mock(side_effect=denied))
    monkeypatch.setattr(group, "refuse_post", Mock())
    directory = Mock(side_effect=[None, visible, None, visible])
    monkeypatch.setattr(group, "listed", directory)

    def twice(read, ready, **options):
        for _ in range(2):
            value = read()
            if ready(value):
                return value
        raise TimeoutError("incomplete")

    monkeypatch.setattr(adapter, "await_result", twice)
    results = {"F29.02": dict.fromkeys(REOPEN, "BLOCKED")}
    adapter.exercise(None, None, results)
    assert [results["F29.02"][part] for part in ("remove", "leave", "reopen")] == [verdict] * 3
    assert directory.call_count == 4


@pytest.mark.parametrize("change", [
    {}, {"organization": "other"}, {"account": "user:other"}, {"conversationId": "elsewhere"},
    {"joinId": "new"}, {"version": "v2"}, {"available": True}, {"phase": "removed"}, {"phase": "waiting"},
])
def test_leave_requires_the_original_terminal_membership(adapter, monkeypatch, change):
    group = adapter.Group((["owner", "member"], ["a", "b"], "org", "agent"), "room")
    initial = {"organization": "org", "account": "user:b", "conversationId": "room",
               "joinId": "old", "version": "v1", "available": True, "phase": "member"}
    waiting = {**initial, "phase": "waiting", "available": False}
    final = {**waiting, "phase": "left", **change}
    group.request = Mock(side_effect=[{"items": [initial]}, {}, {"items": [waiting]}, {"items": [final]}])
    group.roster = Mock(return_value=group.expected(False))
    group.hidden = Mock(return_value=True)
    group.refuse_post = Mock()

    def bounded(read, matches, *args, **kwargs):
        for _ in range(2):
            value = read()
            if matches(value):
                return value
        raise TimeoutError

    monkeypatch.setattr(adapter, "await_result", bounded)
    if change:
        with pytest.raises((TimeoutError, AssertionError)):
            group.depart("leave")
    else:
        group.depart("leave")
        assert group.request.call_count == 4
        group.refuse_post.assert_called_once_with()
    writes = [call for call in group.request.call_args_list if call.args == (1, "members.leave")]
    assert len(writes) == 1 and writes[0].kwargs == {"joinId": "old", "version": "v1"}


@pytest.mark.parametrize("field", ["joinId", "version"])
def test_leave_requires_continuity_while_waiting(adapter, monkeypatch, field):
    group = adapter.Group((["owner", "member"], ["a", "b"], "org", "agent"), "room")
    initial = {"organization": "org", "account": "user:b", "conversationId": "room",
               "joinId": "old", "version": "v1", "available": True, "phase": "member"}
    pending = {**initial, "available": False, "phase": "waiting", field: "replacement"}
    final = {**initial, "available": False, "phase": "left"}
    group.request = Mock(side_effect=[{"items": [initial]}, {}, {"items": [pending]}, {"items": [final]}])
    group.roster = Mock(return_value=group.expected(False))
    group.hidden = Mock(return_value=True)
    group.refuse_post = Mock()
    monkeypatch.setattr(adapter.time, "sleep", lambda _: None)
    with pytest.raises(AssertionError):
        group.depart("leave")
    assert group.request.call_count == 3


@pytest.mark.parametrize("combined", [False, True])
def test_leave_requires_a_complete_departure_before_restart(adapter, monkeypatch, combined):
    results = {"F29.02": dict.fromkeys(REOPEN, "BLOCKED")}
    if combined:
        results["G22"] = dict.fromkeys(HISTORY, "BLOCKED")
    monkeypatch.setattr(adapter, "check_departure", Mock(side_effect=TimeoutError))
    restart = Mock()
    monkeypatch.setattr(adapter, "check_reopen", restart)
    assert adapter.check_history("root", None, results) == []
    restart.assert_not_called()
    assert set(results["F29.02"].values()) == {"BLOCKED"}
    if combined:
        assert results["G22"]["leave"] == results["G22"]["remove"] == "FAIL"
