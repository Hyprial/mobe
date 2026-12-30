"""Offline counterexamples for browser and daemon evidence after group departure."""

import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest
from mobe.kernel import RequestPortError, ipc_errors

E2E = Path(__file__).resolve().parents[5] / "contract/e2e"
PARTS = ("action", "outcome", "recovery")
ADMISSION = {
    "conversationId": "room", "organization": "org", "account": "user:bob",
    "phase": "member", "available": True, "joinId": "join", "version": "v1",
}


def read_once(read, matches, **_):
    value = read()
    if not matches(value):
        raise TimeoutError
    return value


@pytest.fixture
def adapter(monkeypatch):
    monkeypatch.syspath_prepend(str(E2E))
    monkeypatch.syspath_prepend(str(E2E / "product"))
    spec = importlib.util.spec_from_file_location("departure", E2E / "product/group_departure.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr("group_members.await_result", read_once)
    monkeypatch.setattr(module, "daemon_request", Mock(return_value={"orgs": [{"org": "org", "current": True}]}))
    return module


@pytest.fixture
def group(adapter):
    def history(who):
        if who == 1:
            raise RequestPortError(ipc_errors.CONVERSATION_NOT_MEMBER, "left")
        return []

    group = adapter.Group((("owner", "member"), ("alice", "bob"), "org", "agent"), "room")
    group.request = Mock(return_value={"items": [{**ADMISSION, "phase": "left", "available": False}]})
    group.roster = Mock(return_value=group.expected(False))
    group.listed = Mock(return_value=False)
    group.history = Mock(side_effect=history)
    group.post = Mock(side_effect=RequestPortError(ipc_errors.CONVERSATION_NOT_MEMBER, "left"))
    return group


def readback(adapter, group, code="G28", *, observed=None, departure=None, parts=None):
    results = {code: parts if parts is not None else dict.fromkeys(PARTS, "BLOCKED")}
    report = {
        "checks": {code: dict.fromkeys(PARTS, "PASS") if observed is None else observed},
        "departure": {"joinId": "join", "version": "v1"} if departure is None else departure,
    }
    adapter._readback(group, ADMISSION, results, report, read_once)
    return results[code]


@pytest.mark.parametrize(("observed", "expected"), [("PASS", "BLOCKED"), ("FAIL", "FAIL")])
def test_entry_requires_a_legacy_fixture_and_keeps_failures(adapter, group, observed, expected):
    checks = {"action": "PASS", "outcome": "PASS", "recovery": observed}
    assert readback(adapter, group, "G26", observed=checks) == {**checks, "recovery": expected}


def test_browser_pass_cannot_replace_failure_or_add_unsolicited_results(adapter, group):
    parts = {"action": "FAIL", "recovery": "BLOCKED"}
    assert readback(adapter, group, "G26", parts=parts) == {"action": "FAIL", "recovery": "BLOCKED"}


def test_entry_failure_does_not_skip_cancellation(adapter, group):
    group.add = Mock()
    group.listed.return_value = True
    group.request.return_value = {"items": [ADMISSION]}
    results = {code: dict.fromkeys(PARTS, "BLOCKED") for code in ("G26", "G27")}

    def views(root, data, key, codes):
        code = "G26" if "G26" in codes else "G27"
        return {"checks": {code: {"action": "FAIL"}}}

    adapter.check_departures(None, None, results, make_group=lambda _: group, run_views=views, await_result=read_once)
    assert results["G26"]["action"] == results["G27"]["action"] == "FAIL"


@pytest.mark.parametrize(("copies", "outcome"), [(0, "FAIL"), (1, "PASS"), (2, "FAIL")])
def test_cancel_preserves_one_message_then_removal_hides_the_group(adapter, group, copies, outcome):
    group.request.return_value["items"][0]["phase"] = "removed"
    messages = ["取消退出后仍可发言-room"] * copies
    group.history.side_effect = [messages, RequestPortError(ipc_errors.CONVERSATION_NOT_MEMBER, "removed")]
    assert readback(adapter, group, "G27") == {"action": "PASS", "outcome": outcome, "recovery": "PASS"}


def test_exit_hides_group_and_denies_reads_and_writes_to_departed_member(adapter, group):
    assert readback(adapter, group) == dict.fromkeys(PARTS, "PASS")
    group.post.assert_called_once_with(1, "旧资格拒绝")
    group.listed.assert_called_once_with()
    assert any(call.args == (1,) for call in group.history.call_args_list)


@pytest.mark.parametrize("defect", ["visible", "readable", "writable", "wrong-denial", "owner-roster", "available"])
def test_gui_success_cannot_hide_a_membership_violation(adapter, group, defect):
    if defect == "visible":
        group.listed.return_value = True
    elif defect == "readable":
        group.history.side_effect = None
        group.history.return_value = []
    elif defect == "writable":
        group.post.side_effect = None
    elif defect == "wrong-denial":
        group.post.side_effect = RequestPortError("OTHER", "unknown")
    elif defect == "owner-roster":
        group.roster.return_value = group.expected(True)
    else:
        group.request.return_value["items"][0]["available"] = True
    assert readback(adapter, group)["outcome"] == "FAIL"


@pytest.mark.parametrize("checks", [
    {"action": "PASS"},
    {"action": "PASS", "outcome": "PASS"},
    {"action": "PASS", "outcome": "PASS", "recovery": "FAIL"},
])
def test_missing_browser_evidence_does_not_mask_a_successful_post(adapter, group, checks):
    group.post.side_effect = None
    assert readback(adapter, group, observed=checks) == {
        "action": "PASS", "outcome": "FAIL", "recovery": checks.get("recovery", "BLOCKED"),
    }


def test_missing_browser_outcome_cannot_be_promoted_by_daemon_evidence(adapter, group):
    assert readback(adapter, group, observed={"action": "PASS"}) == {
        "action": "PASS", "outcome": "BLOCKED", "recovery": "BLOCKED",
    }


def test_unavailable_directory_is_not_evidence_of_hiding_or_visibility(adapter, group):
    group.listed.return_value = None
    assert readback(adapter, group)["outcome"] == "BLOCKED"


@pytest.mark.parametrize("change", ["joinId", "version", "readback"])
def test_do_not_probe_or_credit_a_different_membership(adapter, group, change):
    departure = {"joinId": "join", "version": "v1"}
    if change == "readback":
        group.request.return_value["items"][0]["joinId"] = "rejoined"
    else:
        departure[change] = "other"
    result = readback(adapter, group, departure=departure)
    assert result["action" if change != "readback" else "outcome"] == "FAIL"
    assert result["recovery"] == "BLOCKED"
    group.post.assert_not_called()


@pytest.mark.parametrize("text", ["退出前未发-", "退出后旧窗口-", "退出后仍可私聊-"])
def test_exit_never_delivers_old_drafts_or_private_messages_to_the_group(adapter, group, text):
    history = group.history.side_effect
    group.history.side_effect = lambda who: history(who) if who else [text + group.key]
    assert readback(adapter, group)["recovery"] == "FAIL"


@pytest.mark.parametrize("expired", ["before", "prepared"])
def test_timeout_does_not_start_another_browser_or_discard_prior_evidence(adapter, group, monkeypatch, expired):
    clock = Mock(return_value=0)
    monkeypatch.setattr(adapter, "monotonic", clock, raising=False)
    monkeypatch.setattr(adapter, "DEADLINE", 900, raising=False)
    group.add = Mock()
    group.listed.return_value = True
    group.request.return_value = {"items": [ADMISSION]}
    results = {code: dict.fromkeys(PARTS, "BLOCKED") for code in ("G26", "G27", "G28")}
    launches = []

    def make_group(data):
        if launches:
            clock.return_value = 760
        return group

    def views(root, data, key, codes):
        launches.append(next(iter(codes)))
        if expired == "before":
            clock.return_value = 760
        return {"checks": {"G26": {"action": "FAIL"}}}

    create = Mock(side_effect=make_group)
    adapter.check_departures(None, None, results, make_group=create, run_views=views, await_result=read_once)
    assert launches == ["G26"]
    assert create.call_count == (1 if expired == "before" else 2)
    assert results["G26"]["action"] == "FAIL"
    assert results["G27"] == results["G28"] == dict.fromkeys(PARTS, "BLOCKED")


@pytest.mark.parametrize("operation", ["roster", "history"])
def test_a_confirmed_owner_denial_is_a_failure_even_when_browser_is_incomplete(adapter, group, operation):
    request = getattr(group, operation)
    request.side_effect = RequestPortError(ipc_errors.CONVERSATION_NOT_MEMBER, "owner refused")
    assert readback(adapter, group, observed={"action": "PASS"})["outcome"] == "FAIL"


def test_remaining_browser_budget_is_recomputed_between_hosts_and_subprocess(adapter, monkeypatch, tmp_path):
    import group_members as members
    from types import SimpleNamespace

    launch = Mock(return_value=SimpleNamespace(launch_url="fixture"))
    stop = Mock()
    browser = Mock(return_value=SimpleNamespace(stdout=b"{}"))
    monkeypatch.setattr(members, "start_isolated_gui_host", launch)
    monkeypatch.setattr(members, "stop_gui_host", stop)
    monkeypatch.setattr(members, "build_browser_child_env", lambda *_: {})
    monkeypatch.setattr(members, "subprocess", SimpleNamespace(run=browser))
    monkeypatch.setattr(members, "time", SimpleNamespace(monotonic=Mock(side_effect=[10, 110, 175])))
    data = ([Mock(), Mock()], ["a", "b"], "org", "agent")
    members.run_views(tmp_path, data, "room", {}, deadline=200)
    assert [call.kwargs["timeout"] for call in launch.call_args_list] == [120, 90]
    assert browser.call_args.kwargs["timeout"] == 25
    assert stop.call_count == 2


def test_expired_browser_stage_closes_an_already_started_host(adapter, monkeypatch, tmp_path):
    import group_members as members
    from types import SimpleNamespace

    launch = Mock(return_value=SimpleNamespace(launch_url="fixture"))
    stop = Mock()
    monkeypatch.setattr(members, "start_isolated_gui_host", launch)
    monkeypatch.setattr(members, "stop_gui_host", stop)
    monkeypatch.setattr(members, "time", SimpleNamespace(monotonic=Mock(side_effect=[1, 201])))
    data = ([Mock(), Mock()], ["a", "b"], "org", "agent")
    with pytest.raises(TimeoutError):
        members.run_views(tmp_path, data, "room", {}, deadline=200)
    stop.assert_called_once()
    launch.assert_called_once()


@pytest.mark.parametrize("code", ["DAEMON_UNAVAILABLE", ipc_errors.CONVERSATION_NOT_MEMBER])
def test_missing_reply_is_not_a_proven_refusal_or_a_leak(adapter, group, code):
    group.post.side_effect = RequestPortError(code, "missing", response_missing=True)
    result = readback(adapter, group)
    assert result == {"action": "PASS", "outcome": "BLOCKED", "recovery": "BLOCKED"}
