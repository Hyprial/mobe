"""#3177. Drive packaged departure views against the two short-lived group-members daemons.

The read-only controls use real rosters, operation IDs and group history. G31 blocks
local receipt persistence before taking the writer offline. A packet lost mid-flight
still needs separate evidence, so that action remains BLOCKED even on success.
"""

from contextlib import ExitStack, closing, contextmanager
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from time import monotonic
from uuid import uuid4

CASES = ("G29", "G30", "G31", "G32")
DEADLINE = monotonic() + 720
TRANSITIONS = {"G29": ("member", "waiting"), "G31": ("verifying", "left"), "G32": ("waiting", "verifying")}
SCRIPT = Path(__file__).resolve().parents[3] / "gui/tests/acceptance/product/group-offline.mjs"


def remaining():
    seconds = DEADLINE - monotonic()
    if seconds <= 0:
        raise OSError("reserved time for isolated daemon cleanup")
    return seconds


def fixture_dir(root, node, label):
    folder = root / label
    if (not root.name.startswith("gm-") or root.is_symlink() or node.root != folder
            or node.env.get("MOBE_SERVICE_AUTOINSTALL") != "0" or node.env.get("MOBE_DAEMON_AUTOSTART") != "0"):
        raise ValueError("expected a disposable group fixture")
    for field, name in (("HARNESS_STATE_DIR", "state"), ("MOBE_HOME", "home")):
        path = folder / name
        if (node.env.get(field) != str(path) or not path.is_dir()
                or path.resolve(strict=True) != root.resolve(strict=True) / label / name):
            raise ValueError("unexpected daemon directory")
    return folder


@contextmanager
def refuse_transition(root, member, cid, code):
    folder = fixture_dir(root, member, "member")
    db_path = folder / "state/group-admission.sqlite3"
    if not re.fullmatch(r"g\.[a-z2-7]{26}", cid) or code not in TRANSITIONS or not db_path.is_file():
        raise ValueError("unexpected admission fixture")
    for suffix in ("", "-wal", "-shm", "-journal"):
        path = db_path.with_name(db_path.name + suffix)
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
            raise ValueError("refusing linked fixture database")
    before, after = TRANSITIONS[code]
    trigger = "test_departure_" + uuid4().hex
    uri = db_path.resolve(strict=True).as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as db:
        if not db.execute("SELECT 1 FROM group_departure WHERE cid=?", (cid,)).fetchone():
            raise ValueError("missing isolated admission")
        db.execute(f"""CREATE TRIGGER {trigger} BEFORE UPDATE OF phase ON group_departure
                       WHEN OLD.cid='{cid}' AND OLD.phase='{before}' AND NEW.phase='{after}'
                       BEGIN SELECT RAISE(ABORT, 'isolated group transition'); END""")
        try:
            yield
        finally:
            db.execute(f"DROP TRIGGER {trigger}")


@contextmanager
def offline(owner):
    from mobe.kernel import RequestPortError, ipc_errors

    def control(command, *args):
        try:
            command(*args)
        except AssertionError as error:
            raise OSError("isolated daemon control unavailable") from error

    remaining()
    control(owner.stop)
    try:
        control(owner.wait_stopped, 40)
        yield
    finally:
        interrupted = sys.exception() is not None
        try:
            control(owner.start)
        except (RequestPortError, ipc_errors.TransientDaemonError, OSError, subprocess.SubprocessError):
            if not interrupted:
                raise
            print("isolated owner restart unavailable")


def record_success(code, checks):
    for part in ("action", "outcome", "recovery"):
        if checks.get(part) == "BLOCKED" and not (code == "G31" and part == "action"):
            checks[part] = "PASS"


def expected_events(entries, member, phase, operation=None):
    expected = ["member-added"]
    if phase in ("removed", "left"):
        expected.append("member-" + phase)
    rows = [row for row in entries if row.get("system", {}).get("memberId") == member]
    return [row["system"]["event"] for row in rows] == expected and (
        operation is None or rows[-1]["messageId"] == operation
    )


def assert_root(group, phase, operation=None):
    remaining()
    result = group.request(0, "history", limit=100)
    if result["recordAvailable"] is not True or result["pageCompleteness"] != "complete" or result["nextCursor"] is not None:
        raise OSError("incomplete root group evidence")
    assert expected_events(result["entries"], group.actors[1], phase, operation)
    assert group.roster(0) == group.expected(phase == "member")


def admission(group):
    remaining()
    row, = group.request(1, "members.leave.status")["items"]
    assert (row["conversationId"], row["account"], row["organization"]) == (group.key, group.actors[1], group.org)
    assert row["joinId"] and row["version"]
    return row


def same_admission(row, initial, phase):
    assert row["joinId"] == initial["joinId"] and row["version"] == initial["version"]
    assert row["phase"] == phase
    if phase in ("waiting", "verifying"):
        assert row["operationId"]
    else:
        assert row["operationId"] is None


def require_hidden(group):
    from mobe.kernel import RequestPortError, ipc_errors

    remaining()
    try:
        hidden = group.hidden(wait_for_directory=True)
    except (RequestPortError, ipc_errors.TransientDaemonError, OSError):
        hidden = None
    assert hidden is not False
    group.refuse_post()
    if hidden is not True:
        raise OSError("incomplete group directory")


def check_hidden(group, initial, phase):
    row = admission(group)
    same_admission(row, initial, phase)
    assert row["available"] is False
    require_hidden(group)
    return row["operationId"]


def wait_for_end(group, initial, phase, await_result, operation=None):
    await_result(lambda: admission(group), lambda row: row["phase"] == phase, 80)
    check_hidden(group, initial, phase)
    assert_root(group, phase, operation)


@contextmanager
def browser(root, group, code, title, marker, initial):
    from _org_network_membership_gui_bridge import (
        _read_single_line_with_timeout, _terminate_process_group, build_browser_child_env, capture_process_group,
        start_isolated_gui_host, stop_gui_host,
    )

    remaining()
    member = group.nodes[1]
    host = start_isolated_gui_host(member.executable, member, protected=set(), base_env=member.env)
    try:
        proc = subprocess.Popen(
            ["node", str(SCRIPT)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", start_new_session=True, env=build_browser_child_env(root / ("browser-" + code)),
        )
        tracked = None
        try:
            tracked = capture_process_group(proc)

            finishing = False

            def step(expected, *, final=False):
                line = _read_single_line_with_timeout(proc.stdout, min(remaining(), 120))
                if line and line.strip() == "failed":
                    raise AssertionError("departure view failed")
                if not line or line.strip() != expected:
                    raise OSError("browser step unavailable")

                def resume():
                    nonlocal finishing
                    remaining()
                    print("continue", file=proc.stdin, flush=True)
                    finishing = final

                return resume

            payload = dict(url=host.launch_url, code=code, group=group.key, title=title, marker=marker,
                           account=group.actors[1], org=group.org, joinId=initial["joinId"], version=initial["version"])
            print(json.dumps(payload), file=proc.stdin, flush=True)
            try:
                yield step
            finally:
                error = sys.exception()
                if error is None or (finishing and not isinstance(error, AssertionError)):
                    step("done")
            if proc.wait(timeout=15) != 0:
                raise OSError("browser stopped unexpectedly")
        finally:
            if proc.poll() is None:
                try:
                    proc.stdin.close()
                    proc.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            _terminate_process_group(proc, group=tracked)
    finally:
        stop_gui_host(host)


def save_failure(root, group, initial, step, ready, await_result, recovering):
    with refuse_transition(root, group.nodes[1], group.key, "G29"):
        ready()
        retry = step("unsaved", final=True)
        row = admission(group)
        same_admission(row, initial, "member")
        assert row["available"] is True
        assert group.roster(1) == group.expected(True)
        assert_root(group, "member")
    recovering()
    retry()
    wait_for_end(group, initial, "left", await_result)


def cancel_waiting(group, initial, step, ready, await_result, recovering):
    owner = group.nodes[0]
    with offline(owner):
        ready()
        cancel = step("reopened")
        check_hidden(group, initial, "waiting")
        recovering()
        cancel()
        resume = step("cancelled")
        restored = admission(group)
        assert restored["phase"] == "member" and restored["operationId"] is None
        assert restored["joinId"] == initial["joinId"] and restored["version"] != initial["version"]
        assert restored["available"] is False
        require_hidden(group)
    current = await_result(lambda: admission(group), lambda row: row["available"] is True, 80)
    same_admission(current, restored, "member")
    assert group.roster(1) == group.expected(True)
    assert_root(group, "member")
    resume()
    confirm_again = step("again")
    with offline(owner):
        confirm_again()
        finish = step("retained", final=True)
        operation = check_hidden(group, restored, "waiting")
    finish()
    wait_for_end(group, restored, "left", await_result, operation)


def lost_answer(root, group, initial, step, ready, await_result, recovering):
    from mobe.kernel import RequestPortError, ipc_errors

    with ExitStack() as stack:
        with refuse_transition(root, group.nodes[1], group.key, "G31"):
            ready()
            check = step("verifying")
            await_result(lambda: group.roster(0), lambda rows: rows == group.expected(False))
            first = check_hidden(group, initial, "verifying")
            assert_root(group, "left", first)
            stack.enter_context(offline(group.nodes[0]))
        recovering()
        check()
        reconnect = step("checked", final=True)
        try:
            group.request(1, "members.leave.cancel", joinId=initial["joinId"], version=initial["version"])
        except RequestPortError as error:
            assert error.code == ipc_errors.INVALID_ARGUMENT
        else:
            raise AssertionError("sent departure was cancellable")
        assert check_hidden(group, initial, "verifying") == first
    reconnect()
    wait_for_end(group, initial, "left", await_result, first)


def removed_first(root, group, initial, step, ready, await_result, recovering):
    with refuse_transition(root, group.nodes[1], group.key, "G32"):
        ready()
        finish = step("waiting", final=True)
        check_hidden(group, initial, "waiting")
        removed = group.request(0, "members.remove", memberId=group.actors[1], idempotencyKey=uuid4().hex)
        assert removed["ok"] and removed["entryId"]
    recovering()
    finish()
    wait_for_end(group, initial, "removed", await_result, removed["entryId"])


def exercise_offline(root, data, results, *, group_type, create_group, await_result):
    from _daemon_runner import short_temp_root
    from _org_network_membership_gui_bridge import ScenarioFailure
    from mobe.kernel import RequestPortError, ipc_errors

    def recovering():
        nonlocal stage
        stage = "recovery"

    for code in CASES:
        if code not in results:
            continue
        checks = results[code]
        stage = None
        try:
            remaining()
            if root.parent.resolve() != short_temp_root().resolve():
                raise ValueError("expected temporary group root")
            owner, member = data[0]
            fixture_dir(root, owner, "owner")
            fixture_dir(root, member, "member")
            title = "退出检查" + code
            group = group_type(data, create_group(data, title))
            remaining()
            group.add()
            remaining()
            marker = "离线核对" + uuid4().hex
            group.post(0, marker)
            await_result(lambda: group.history(1), lambda rows: marker in rows)
            initial = admission(group)
            assert initial["phase"] == "member" and initial["available"] is True and initial["operationId"] is None
            assert_root(group, "member")
            with browser(root, group, code, title, marker, initial) as step:
                stage = "action" if code != "G31" else None
                ready = step("ready")
                stage = "outcome"
                if code == "G29":
                    save_failure(root, group, initial, step, ready, await_result, recovering)
                elif code == "G30":
                    cancel_waiting(group, initial, step, ready, await_result, recovering)
                elif code == "G31":
                    lost_answer(root, group, initial, step, ready, await_result, recovering)
                elif code == "G32":
                    removed_first(root, group, initial, step, ready, await_result, recovering)
            assert_root(group, "removed" if code == "G32" else "left")
            record_success(code, checks)
        except ScenarioFailure as error:
            print(code, "isolated fixture unavailable", type(error).__name__)
        except AssertionError:
            if stage in checks:
                checks[stage] = "FAIL"
            else:
                print(code, "isolated departure setup unavailable")
        except (RequestPortError, ipc_errors.TransientDaemonError, OSError, ValueError, subprocess.SubprocessError,
                KeyError, sqlite3.Error) as error:
            print(code, "isolated departure check unavailable", type(error).__name__)


def run_cases(root, data, results):
    from group_members import Group, await_result, create_group

    exercise_offline(
        root, data, results, group_type=Group, create_group=create_group, await_result=await_result,
    )


if __name__ == "__main__":
    from group_members import run_suite

    run_suite(run_cases)
