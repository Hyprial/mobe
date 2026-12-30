"""Fault boundaries and evidence checks for #3177's isolated departure scenarios."""

from contextlib import closing, nullcontext
from pathlib import Path
import runpy
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


SCRIPT = Path(__file__).resolve().parents[5] / "contract/e2e/product/group_offline.py"
CID = "g." + "a" * 26
OTHER = "g." + "b" * 26


@pytest.fixture
def offline():
    return SimpleNamespace(**runpy.run_path(str(SCRIPT)))


@pytest.fixture
def isolated(tmp_path):
    root = tmp_path / "gm-example"
    folder = root / "member"
    home, state = folder / "home", folder / "state"
    home.mkdir(parents=True)
    state.mkdir()
    node = SimpleNamespace(root=folder, env={"MOBE_HOME": str(home), "HARNESS_STATE_DIR": str(state),
                                            "MOBE_SERVICE_AUTOINSTALL": "0", "MOBE_DAEMON_AUTOSTART": "0"})
    with closing(sqlite3.connect(state / "group-admission.sqlite3", isolation_level=None)) as db:
        db.execute("CREATE TABLE group_departure (cid TEXT PRIMARY KEY, phase TEXT)")
        db.executemany("INSERT INTO group_departure VALUES (?, 'member')", [(CID,), (OTHER,)])
        yield root, node, db


@pytest.mark.parametrize("code,before,after", [
    ("G29", "member", "waiting"), ("G31", "verifying", "left"), ("G32", "waiting", "verifying"),
])
def test_only_one_transition_of_one_group_fails_and_aborted_cases_clean_up(offline, isolated, code, before, after):
    root, node, db = isolated
    db.execute("UPDATE group_departure SET phase=?", (before,))
    with pytest.raises(TimeoutError):
        with offline.refuse_transition(root, node, CID, code):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute("UPDATE group_departure SET phase=? WHERE cid=?", (after, CID))
            db.execute("UPDATE group_departure SET phase=? WHERE cid=?", (after, OTHER))
            assert db.execute("SELECT phase FROM group_departure WHERE cid=?", (CID,)).fetchone() == (before,)
            raise TimeoutError
    db.execute("UPDATE group_departure SET phase=? WHERE cid=?", (after, CID))
    assert db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='trigger'").fetchone() == (0,)


@pytest.mark.parametrize("bad", ["state", "root", "not-test", "link", "unknown-group"])
def test_fault_cannot_open_an_unrelated_database(offline, isolated, monkeypatch, bad):
    root, node, db = isolated
    if bad == "state":
        node.env["HARNESS_STATE_DIR"] = str(root.parent)
    elif bad == "root":
        node.root = root.parent
    elif bad == "not-test":
        root = root.parent
    elif bad == "link":
        (root / "alias").hardlink_to(node.root / "state/group-admission.sqlite3")
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("opened database outside the fixture"))
    with pytest.raises(ValueError), offline.refuse_transition(root, node, "invalid" if bad == "unknown-group" else CID, "G29"):
        pytest.fail("fault installed outside fixture")


@pytest.mark.parametrize("events,expected", [
    (["member-added", "member-removed"], True),
    (["member-added", "member-removed", "member-left"], False),
    (["member-added", "member-left"], False),
    (["member-added", "member-removed", "member-removed"], False),
])
def test_only_one_matching_end_of_membership_counts(offline, events, expected):
    rows = [{"system": {"memberId": "user:b", "event": event}} for event in events]
    rows.append({"system": {"memberId": "user:c", "event": "member-left"}})
    assert offline.expected_events(rows, "user:b", "removed") is expected


def test_verifying_does_not_count_as_a_real_delivery_interruption(offline):
    checks = dict.fromkeys(("action", "outcome", "recovery"), "BLOCKED")
    offline.record_success("G31", checks)
    assert checks == {"action": "BLOCKED", "outcome": "PASS", "recovery": "PASS"}


def test_root_event_must_match_the_original_operation(offline):
    rows = [{"system": {"memberId": "user:b", "event": "member-added"}, "messageId": "join"},
            {"system": {"memberId": "user:b", "event": "member-left"}, "messageId": "original"}]
    assert offline.expected_events(rows, "user:b", "left", "original")
    assert not offline.expected_events(rows, "user:b", "left", "new")


def test_authority_restarts_even_when_the_browser_fails(offline):
    calls = []
    owner = SimpleNamespace(stop=lambda: calls.append("stop"), wait_stopped=lambda _: calls.append("confirmed"),
                            start=lambda: calls.append("start"))
    with pytest.raises(TimeoutError), offline.offline(owner):
        raise TimeoutError
    assert calls == ["stop", "confirmed", "start"]


@pytest.fixture
def exercise(offline, monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(SCRIPT.parents[1]))
    import _daemon_runner

    monkeypatch.setattr(_daemon_runner, "short_temp_root", lambda: tmp_path)
    namespace = offline.exercise_offline.__globals__
    owner, member = Mock(), Mock()
    group = Mock(nodes=(owner, member), actors=["owner", "member"], org="org", key=CID)
    initial = dict(phase="member", available=True, operationId=None, joinId="join", version="first")
    step = Mock()
    monkeypatch.setitem(namespace, "fixture_dir", Mock())
    monkeypatch.setitem(namespace, "assert_root", Mock())
    monkeypatch.setitem(namespace, "admission", Mock(return_value=initial))
    monkeypatch.setitem(namespace, "browser", lambda *args: nullcontext(step))
    monkeypatch.setitem(namespace, "refuse_transition", lambda *args: nullcontext())
    for name in ("save_failure", "cancel_waiting", "lost_answer", "removed_first"):
        monkeypatch.setitem(namespace, name, Mock())

    def run(*codes):
        results = {code: dict.fromkeys(("action", "outcome", "recovery"), "BLOCKED") for code in codes}
        offline.exercise_offline(tmp_path / "gm-test", ((owner, member),), results, group_type=lambda *_: group,
                                 create_group=lambda *_: CID, await_result=Mock())
        return results

    return SimpleNamespace(run=run, group=group, initial=initial, step=step, namespace=namespace)


@pytest.mark.parametrize("error", [TimeoutError(), AssertionError()])
def test_unavailable_setup_never_counts_as_a_failed_action(exercise, error):
    exercise.group.add.side_effect = [error, error, None]
    results = exercise.run("G29", "G31", "G32")
    assert set(results["G29"].values()) == set(results["G31"].values()) == {"BLOCKED"}
    assert set(results["G32"].values()) == {"PASS"}


def test_incomplete_membership_does_not_discard_other_cases(exercise):
    exercise.namespace["save_failure"].side_effect = AssertionError()
    exercise.namespace["admission"].side_effect = [exercise.initial, {}, exercise.initial]
    results = exercise.run("G29", "G30", "G32")
    assert results["G29"]["outcome"] == "FAIL"
    assert set(results["G30"].values()) == {"BLOCKED"}
    assert set(results["G32"].values()) == {"PASS"}


def test_transient_daemon_failure_preserves_prior_and_later_observations(exercise):
    from mobe.kernel import ipc_errors

    exercise.namespace["save_failure"].side_effect = AssertionError()
    exercise.namespace["cancel_waiting"].side_effect = ipc_errors.DaemonRestoringError("busy")
    results = exercise.run("G29", "G30", "G31", "G32")
    assert results["G29"]["outcome"] == "FAIL"
    assert set(results["G30"].values()) == {"BLOCKED"}
    assert results["G31"] == {"action": "BLOCKED", "outcome": "PASS", "recovery": "PASS"}
    assert set(results["G32"].values()) == {"PASS"}


@pytest.mark.parametrize(("hidden", "accepted", "expected"), [
    (None, False, "BLOCKED"), (None, True, "FAIL"), (TimeoutError(), True, "FAIL"),
    (False, False, "FAIL"), (True, False, "PASS"),
])
def test_unavailable_directory_does_not_conceal_an_accepted_post(offline, exercise, hidden, accepted, expected):
    group = exercise.group
    group.hidden.side_effect = lambda *, wait_for_directory=False: hidden if wait_for_directory else hidden is True
    if isinstance(hidden, TimeoutError):
        group.hidden.side_effect = hidden
    if accepted:
        group.refuse_post.side_effect = AssertionError("old post accepted")

    def inspect(*args):
        exercise.namespace["admission"].return_value = dict(exercise.initial, available=False, phase="left")
        offline.check_hidden(group, exercise.initial, "left")

    exercise.namespace["lost_answer"].side_effect = inspect
    result = exercise.run("G31")["G31"]
    assert result["action"] == "BLOCKED"
    assert result["outcome"] == expected
    if accepted:
        group.refuse_post.assert_called_once()


def test_recovery_failure_does_not_blame_the_save_error(offline, exercise):
    exercise.namespace["save_failure"] = offline.save_failure
    exercise.group.roster.return_value = exercise.group.expected.return_value
    exercise.namespace["wait_for_end"] = Mock(side_effect=AssertionError("retry exposed history"))
    results = exercise.run("G29")
    assert results["G29"]["outcome"] != "FAIL"
    assert results["G29"]["recovery"] == "FAIL"


def test_missing_history_is_not_a_wrong_event(offline, exercise):
    exercise.group.request.return_value = dict(recordAvailable=False, pageCompleteness="partial")
    exercise.namespace["removed_first"].side_effect = lambda *args: offline.assert_root(exercise.group, "removed")
    assert set(exercise.run("G32")["G32"].values()) == {"BLOCKED"}


def test_no_new_fixture_when_only_teardown_time_remains(exercise, monkeypatch):
    monkeypatch.setitem(exercise.namespace, "monotonic", lambda: float("inf"))
    assert set(exercise.run("G32")["G32"].values()) == {"BLOCKED"}
    exercise.group.add.assert_not_called()


def test_failed_outcome_survives_restart_failure(offline):
    from mobe.kernel import ipc_errors

    owner = Mock()
    owner.start.side_effect = ipc_errors.DaemonRestoringError("busy")
    with pytest.raises(AssertionError, match="history exposed"), offline.offline(owner):
        raise AssertionError("history exposed")
    owner.start.assert_called_once_with()


@pytest.mark.parametrize(("last_line", "expected"), [("failed", "FAIL"), ("done", "BLOCKED"), ("", "BLOCKED")])
def test_final_view_failure_survives_an_unavailable_readback(offline, exercise, monkeypatch, last_line, expected):
    import _org_network_membership_gui_bridge as bridge

    host = SimpleNamespace(launch_url="https://example.invalid")
    process = Mock()
    process.poll.return_value = process.wait.return_value = 0
    stopped, terminated = Mock(), Mock()
    monkeypatch.setattr(bridge, "start_isolated_gui_host", lambda *_args, **_kwargs: host)
    monkeypatch.setattr(bridge, "stop_gui_host", stopped)
    monkeypatch.setattr(bridge, "capture_process_group", Mock())
    monkeypatch.setattr(bridge, "_terminate_process_group", terminated)
    monkeypatch.setattr(bridge, "build_browser_child_env", lambda path: {})
    monkeypatch.setattr(bridge, "_read_single_line_with_timeout", Mock(side_effect=["ready", "unsaved", last_line]))
    monkeypatch.setattr(offline.subprocess, "Popen", Mock(return_value=process))
    exercise.namespace["browser"] = offline.browser
    exercise.namespace["save_failure"] = offline.save_failure
    exercise.group.roster.return_value = exercise.group.expected.return_value
    exercise.namespace["wait_for_end"] = Mock(side_effect=TimeoutError())
    assert exercise.run("G29")["G29"]["recovery"] == expected
    stopped.assert_called_once_with(host)
    terminated.assert_called_once()
