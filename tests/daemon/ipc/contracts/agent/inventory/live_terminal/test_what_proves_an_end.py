"""What a stop, a deletion and a reset may call ended, and whose program they leave alone (#2951, first review).

- hc keeps the record of a terminal whose holder died, with its process number, and calls it
  "finished" at once.  Measured with hc 0.1.22: a program that ignores a hangup went on for
  less than a second after that.  ``_lose_holder`` leaves such a record.
- ``Other`` is a program of somebody else under a process number mobe reads.  It has to live on.
- ``_beside_a_holder`` is a host whose core is gone while a holder still answers: only then
  may a stop start the core.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from dataclasses import replace
from typing import Any

import pytest

from mobe.core.app.terminals import members
from mobe.core.app.terminals.client import rpc
from mobe.kernel import DaemonRequestError, listen_local_ipc
from tests.daemon.ipc.contracts.agent.inventory.live_terminal.programs import _alive, _restart, _run, _stop

SECOND_LAUNCH = "b" * 32


@pytest.fixture
def ending():
    with ExitStack() as stack:
        yield stack


@pytest.fixture
def other(ending) -> subprocess.Popen:
    program = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    ending.callback(program.wait)
    ending.callback(program.kill)
    return program


def _lose_holder(world, *, reason: str = "holder_lost", finished_ms: int | None = None) -> Any:
    record = world.host._terminals[world.terminal]
    record.state, record.reason = "finished", reason
    record.finished_ms = int(time.time() * 1000) if finished_ms is None else finished_ms
    return record


def _refused(answer: dict[str, Any], *words: str) -> bool:
    return answer.get("code") == "HARNESS_IO_FAILED" and all(word in answer["error"] for word in words)


def test_a_program_that_outlives_its_holder_is_not_called_ended(world) -> None:
    world.start_host()
    own = _run(world)
    _restart(world)
    _lose_holder(world)
    answer = _stop(world)
    seen = world.measure("the holder is gone, the program is not", answer=answer)
    assert _refused(answer, f"process {own[0].pid} is still running", "stop it again"), seen
    assert _alive(own) == [True] and world.stored() == "stopped", seen
    own[0].kill()
    own[0].wait()
    assert _stop(world)["ok"] and world.stored() is None


def test_a_stop_waits_for_a_program_that_ends_after_its_holder(world, waits) -> None:
    world.start_host()
    own = _run(world)
    _restart(world)
    _lose_holder(world)
    timer = threading.Timer(0.4, lambda: (own[0].kill(), own[0].wait()))
    world.timers.append(timer)
    timer.start()
    answer = _stop(world)
    seen = world.measure("the program ends a moment later", answer=answer, waits=len(waits))
    assert answer["ok"] and _alive(own) == [False] and len(waits) == 1 and world.stored() is None, seen


@pytest.mark.parametrize("record", ["finished long ago", "stopped_by_restart", "host_shutdown", "server_stop"])
def test_an_old_process_number_in_use_again_does_not_block_a_stop(world, other, waits, record) -> None:
    world.start_host()
    own = _run(world)
    _restart(world)
    own[0].kill()
    own[0].wait()
    lost = (_lose_holder(world, finished_ms=int(time.time() * 1000) - 60_000) if record == "finished long ago"
            else _lose_holder(world, reason=record))
    lost.pid = other.pid
    answer = _stop(world)
    seen = world.measure("another program has the number", answer=answer)
    assert answer["ok"] and world.stored() is None and waits == [], seen
    assert _alive([other]) == [True], seen


@pytest.mark.parametrize("missing", ["the start of the process", "the end of the terminal"])
def test_without_both_times_the_number_counts_as_the_program(world, monkeypatch, missing) -> None:
    world.start_host()
    own = _run(world)
    _restart(world)
    record = _lose_holder(world, finished_ms=int(time.time() * 1000) - 60_000)
    if missing == "the end of the terminal":
        record.finished_ms = None
    else:
        from mobe.core.app.terminals import member_end

        monkeypatch.setattr(member_end, "process_start_ms", lambda _pid: None, raising=False)
    answer = _stop(world)
    assert _refused(answer, "is still running") and _alive(own) == [True], answer


@pytest.mark.parametrize("known", ["the end", "only the creation", "no time"])
@pytest.mark.parametrize(("boot", "over"), [
    ("after the record", True), ("just after the record", False), ("before the record", False), ("cannot be read", False),
])
def test_a_lost_terminal_without_a_number_is_over_after_a_restart_of_the_computer(
    world, monkeypatch, boot, over, known,
) -> None:
    """The host runs again, started by another Agent, and still lists the old record."""
    from mobe.core.app.terminals import member_end

    world.start_host()
    _run(world)
    _restart(world)
    record = _lose_holder(world)
    record.pid, last = None, record.finished_ms
    record.created_ms = last if known == "only the creation" else 0
    record.finished_ms = last if known == "the end" else None
    over = over and known != "no time"
    later = {"after the record": 60_000, "just after the record": 500, "before the record": -60_000}
    booted = last + later[boot] if boot in later else None
    monkeypatch.setattr(member_end, "process_start_ms", lambda pid: booted if pid == 1 else None, raising=False)
    answer = _stop(world)
    seen = world.measure("a lost terminal without a process number", answer=answer)
    assert (answer["ok"] and world.stored() is None) if over else (
        _refused(answer, "cannot be confirmed", "restart the computer") and world.stored() == "stopped"), seen


def test_a_number_from_before_the_restart_of_the_computer_is_not_looked_at(world, monkeypatch, other, waits) -> None:
    """Without the end of the terminal only its creation tells that another program has the number."""
    from mobe.core.app.terminals import member_end

    world.start_host()
    _run(world)
    _restart(world)
    record = _lose_holder(world)
    record.pid, record.finished_ms, record.created_ms = other.pid, None, 1_700_000_000_000
    monkeypatch.setattr(member_end, "process_start_ms", lambda _pid: 1_700_000_060_000, raising=False)
    answer = _stop(world)
    seen = world.measure("the computer was restarted", answer=answer)
    assert answer["ok"] and world.stored() is None and waits == [] and _alive([other]) == [True], seen


@pytest.mark.parametrize("error", [TimeoutError("no answer"), PermissionError("not allowed")])
def test_a_host_that_cannot_be_reached_is_not_a_host_that_is_gone(world, monkeypatch, error) -> None:
    world.start_host()
    own = _run(world)
    _restart(world)

    def connect(*_args: Any, **_options: Any) -> Any:
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(rpc, "connect_local_ipc", connect)
        answer = _stop(world)
    seen = world.measure("the host cannot be reached", answer=answer)
    assert _refused(answer, "cannot be checked", "stop it again", "restart the computer"), seen
    assert _alive(own) == [True] and world.stored() == "stopped", seen


def test_two_codex_terminals_of_different_launches_are_left_alone(world) -> None:
    world.start_host()
    own = _run(world, harness="codex")
    _restart(world, harness="codex")
    world.host._terminals[world.terminal].labels["mobe.launch_id"] = SECOND_LAUNCH
    answer = _stop(world)
    seen = world.measure("two launches", answer=answer)
    assert _refused(answer, "cannot be confirmed") and _alive(own) == [True, True], seen


def test_a_process_that_changed_after_the_look_is_not_ended(world, other, monkeypatch) -> None:
    world.start_host()
    own = _run(world)
    _restart(world)
    supervisor = members.member_supervisor(world.app)
    stop = supervisor.stop_member_terminal

    def late(row: Any, **options: Any) -> None:
        if not options.get("ended_only"):
            world.host._terminals[row.ref].pid = other.pid
        stop(row, **options)

    world.programs.append(other)
    monkeypatch.setattr(supervisor, "stop_member_terminal", late)
    answer = _stop(world)
    seen = world.measure("the process changed", answer=answer)
    assert _refused(answer, "cannot be confirmed") and _alive([other, *own]) == [True, True], seen


def test_a_launch_that_replaced_the_listed_one_is_not_ended(world, monkeypatch) -> None:
    world.start_host()
    own = _run(world)
    _restart(world, row=False)
    supervisor = members.member_supervisor(world.app)
    unclaimed = supervisor.unclaimed_members

    def then_replaced(agent_id: str) -> Any:
        found = unclaimed(agent_id)
        world.host._terminals[world.terminal].labels["mobe.launch_id"] = SECOND_LAUNCH
        return found

    monkeypatch.setattr(supervisor, "unclaimed_members", then_replaced)
    answer = _stop(world)
    seen = world.measure("a new launch after the list", answer=answer)
    assert _alive(own) == [True] and answer == {"ok": True, "removed": []}, seen


def test_a_new_agent_of_the_same_name_is_not_stopped_instead(world, monkeypatch) -> None:
    """The stop knew the Agent that was then deleted; the name now belongs to a new one with its own program."""
    world.start_host()
    _restart(world)
    before = world.app.agents.list()
    operation = world._answer("agent.destroy.preview", {"name": "writer"})["operationId"]
    assert world._answer("agent.destroy", {"operationId": operation})["ok"]
    assert world._answer("agent.create", {"name": "writer"})["ok"]
    agent = world.app.agents.require("writer")
    new = _run(world, agent_id=agent.agent_id)
    world.app.desired_state.upsert_harness(replace(world.row, status="stopped"))
    monkeypatch.setattr(world.app.agents, "list", lambda: before)
    answer = _stop(world)
    seen = world.measure("the Agent was replaced", answer=answer, new=agent.agent_id)
    assert agent.agent_id != world.agent.agent_id and agent.entity_token != world.agent.entity_token, seen
    assert _alive(new) == [True] and world.terminal in world.host._terminals, seen
    assert _refused(answer, "created while the stop was under way", "Stop it again"), seen


def test_an_agent_made_after_the_stop_began_is_left_alone(world, monkeypatch) -> None:
    world.start_host()
    new = _run(world)
    _restart(world, row=False)
    monkeypatch.setattr(world.app.agents, "list", lambda: ())
    answer = _stop(world)
    seen = world.measure("the name did not exist when the stop began", answer=answer)
    assert _alive(new) == [True] and answer == {"ok": True, "removed": []}, seen


def test_a_program_without_a_row_and_without_its_holder_is_still_found(world) -> None:
    world.start_host()
    own = _run(world)
    _restart(world, row=False)
    _lose_holder(world)
    answer = _stop(world)
    operation = world._answer("agent.destroy.preview", {"name": "writer"})["operationId"]
    deleted = world._answer("agent.destroy", {"operationId": operation})
    seen = world.measure("neither a row nor a holder", answer=answer, deleted=deleted)
    assert _refused(answer, f"process {own[0].pid} is still running") and _alive(own) == [True], seen
    assert not deleted["ok"] and "is still running" in deleted["cause"], seen
    assert world.app.agents.get("writer") is not None, seen


def test_the_next_stop_really_tries_again(world) -> None:
    """The first stop failed; the terminal is still listed and has no row."""
    world.start_host()
    own = _run(world, member="second")
    _restart(world, row=False)
    world.host.stubborn = True
    first = _stop(world)
    world.host.stubborn = False
    second = _stop(world)
    seen = world.measure("two stops", first=first, second=second)
    assert _refused(first, "member second", "is still running"), seen
    assert second["ok"] and second["endedPrograms"] == ["second"] and _alive(own) == [False], seen


def test_a_failed_look_does_not_forget_what_was_not_confirmed(world, monkeypatch) -> None:
    from mobe.core.app.terminals import member_end

    world.start_host()
    own = _run(world)
    _restart(world)
    world.host.forgets = True
    first = _stop(world)

    def broken(*_args: Any) -> bool:
        raise ValueError("the process table cannot be read")

    with monkeypatch.context() as patch:
        patch.setattr(member_end, "_has_ended", broken)
        second = _stop(world)
    third = _stop(world)
    seen = world.measure("the look failed once", first=first, second=second, third=third)
    assert _refused(first, "is still running") and _refused(second, "Not stopped: "), seen
    assert _refused(third, f"process {own[0].pid} is still running") and _alive(own) == [True], seen


def test_a_birth_that_was_read_late_is_no_proof_of_an_end(world, monkeypatch) -> None:
    from mobe.core.app.terminals import member_end

    world.start_host()
    own = _run(world)
    _restart(world)
    _lose_holder(world)
    read, reads = member_end.process_birth_identity, []

    def first_unreadable(pid: int) -> str | None:
        reads.append(pid)
        return None if len(reads) == 1 else read(pid)

    monkeypatch.setattr(member_end, "process_birth_identity", first_unreadable)
    answer = _stop(world)
    seen = world.measure("the first read gave nothing", answer=answer, reads=len(reads))
    assert _refused(answer, "Not stopped: ") and _alive(own) == [True] and world.stored() == "stopped", seen


def test_a_record_of_a_program_that_goes_on_is_not_removed(world, monkeypatch) -> None:
    """The first look finds nothing; the one before the removal finds a lost holder and a living program."""
    world.start_host()
    own = _run(world)
    _restart(world)
    supervisor = members.member_supervisor(world.app)
    read, looks = supervisor.member_roles_snapshot, []

    def later(keys: Any) -> Any:
        looks.append(keys)
        if len(looks) == 1:
            _lose_holder(world)
            return ()
        return read(keys)

    monkeypatch.setattr(supervisor, "member_roles_snapshot", later)
    answer = _stop(world)
    seen = world.measure("the record appeared late", answer=answer, looks=len(looks))
    assert len(looks) > 1 and world.terminal in world.host._terminals and _alive(own) == [True], seen
    assert _refused(answer, "Not stopped: ", "cannot be confirmed"), seen


def test_one_agent_that_cannot_be_looked_up_does_not_keep_the_others(world, monkeypatch) -> None:
    world.start_host()
    reader = world.app.agents.require("reader").agent_id
    own, theirs = _run(world), _run(world, member="reader", agent_id=reader)
    _restart(world, row=False)
    supervisor = members.member_supervisor(world.app)
    unclaimed = supervisor.unclaimed_members

    def one_fails(agent_id: str) -> Any:
        if agent_id == world.agent.agent_id:
            raise ValueError("a record cannot be read")
        return unclaimed(agent_id)

    monkeypatch.setattr(supervisor, "unclaimed_members", one_fails)
    answer = world.app.lifecycle_down({"all": True, "agentsOnly": True})
    seen = world.measure("one look fails", answer=answer)
    assert _alive(own) == [True] and _alive(theirs) == [False], seen
    assert answer["endedPrograms"] == ["reader"] and "could not be checked" in answer["warnings"][0], seen


def test_a_deletion_has_one_time_for_all_its_members(world) -> None:
    world.start_host()
    names = ("editor", "second", "third")
    programs = [program for member in names for program in _run(world, member=member)]
    _restart(world)
    for member in names[1:]:
        world.app.desired_state.upsert_harness(replace(world.row, member=member, status="stopped"))
    kill = world.host._finish

    def slowly(address: str, *how: Any) -> None:
        timer = threading.Timer(0.6, kill, (address, *how))
        world.timers.append(timer)
        timer.start()

    world.host._finish = slowly
    operation = world._answer("agent.destroy.preview", {"name": "writer"})["operationId"]
    begun = time.monotonic()
    answer = world._answer("agent.destroy", {"operationId": operation})
    seconds = round(time.monotonic() - begun, 1)
    seen = world.measure("three slow members, one second", answer=answer, seconds=seconds)
    assert not answer["ok"] and "is still running" in answer["cause"] and any(_alive(programs)), seen


def test_a_reset_waits_for_a_start_under_way(world, monkeypatch) -> None:
    world.start_host()
    own = _run(world, member="second")
    _restart(world, row=False)
    operation = world._answer("agent.reset.preview", {"name": "writer"})["operationId"]
    monkeypatch.setattr(world.app._harnesses.actor, "has_inflight_start", lambda actor: actor == world.agent.actor)
    answer = world._answer("agent.reset", {"operationId": operation})
    seen = world.measure("a member starts", answer=answer)
    assert _alive(own) == [True] and answer.get("code") == "LIFECYCLE_OPERATION_UNSETTLED", seen
    assert answer["error"] == (
        "Nothing was reset. The Agent is starting. Wait until that has ended, then reset it again."), seen


def test_the_next_stop_asks_for_a_member_the_host_forgot(world) -> None:
    """Without a row and without a terminal only the memory of the first stop is left."""
    world.start_host()
    own = _run(world, member="second")
    _restart(world, row=False)
    world.host.forgets = True
    answers = [_stop(world), _stop(world)]
    seen = world.measure("the host forgot the member", answers=answers)
    assert all(_refused(answer, "member second", "is still running") for answer in answers), seen
    assert _alive(own) == [True], seen
    own[0].kill()
    own[0].wait()
    assert _stop(world)["ok"]


def test_a_stop_that_starts_the_host_ends_no_program_of_another_agent(world, ending, monkeypatch) -> None:
    world.start_host()
    reader = world.app.agents.require("reader").agent_id
    own, theirs = _run(world), _run(world, member="reader", agent_id=reader)
    world.app.desired_state.upsert_harness(replace(world.row, name="reader", member="reader", status="stopped"))
    _restart(world)
    terminals, start = world.host._terminals, world.start_host
    world._end_host()
    holder = listen_local_ipc(world.endpoint.with_name("hc.holder.0a1b2c3d.sock"))
    ending.callback(holder.close)

    def start_beside_the_holder() -> None:
        start()
        world.host._terminals = terminals

    monkeypatch.setattr(world, "start_host", start_beside_the_holder)
    world.host_starts = 0
    answer = _stop(world)
    seen = world.measure("the core was gone beside its holder", answer=answer)
    assert world.host_starts == 1 and answer["ok"] and _alive(own) == [False], seen
    assert _alive(theirs) == [True], seen


def test_a_stop_does_not_wait_for_a_start_that_holds_the_lock(world, ending) -> None:
    world.start_host()
    own = _run(world)
    _restart(world)
    lock, held, done = members.member_supervisor(world.app)._lifecycle_lock, threading.Event(), threading.Event()

    def hold() -> None:
        with lock:
            held.set()
            done.wait(8)

    holder = threading.Thread(target=hold)
    holder.start()
    ending.callback(holder.join)
    ending.callback(done.set)
    assert held.wait(5)
    begun = time.monotonic()
    answer = _stop(world)
    seconds = round(time.monotonic() - begun, 1)
    seen = world.measure("a start holds the lock", answer=answer, seconds=seconds)
    assert seconds < 4 and _refused(answer, "stop it again") and _alive(own) == [True], seen


@pytest.mark.parametrize("fault", ["a failed command", "a command without an end", "a terminal that is no match"])
def test_one_agent_that_cannot_be_stopped_does_not_keep_the_others(world, monkeypatch, fault) -> None:
    world.start_host()
    reader = world.app.agents.require("reader").agent_id
    own = _run(world, without="mobe.role" if fault == "a terminal that is no match" else None)
    theirs = _run(world, member="reader", agent_id=reader)
    world.app.desired_state.upsert_harness(replace(world.row, name="reader", member="reader", status="stopped"))
    _restart(world)
    supervisor = members.member_supervisor(world.app)
    read = supervisor.member_roles_snapshot
    errors = {"a failed command": subprocess.CalledProcessError(1, ["hc"]),
              "a command without an end": subprocess.TimeoutExpired(["hc"], 30)}

    def snapshot(keys: Any) -> Any:
        if fault in errors and keys[0].agent_id == world.agent.agent_id:
            raise errors[fault]
        return read(keys)

    monkeypatch.setattr(supervisor, "member_roles_snapshot", snapshot)
    with pytest.raises(DaemonRequestError) as refused:
        world.app.lifecycle_down({"all": True, "agentsOnly": True})
    answer = {"code": refused.value.code, "error": str(refused.value)}
    seen = world.measure("one of two fails", answer=answer)
    assert _alive(own) == [True] and _alive(theirs) == [False], seen
    assert _refused(answer, "Agent writer, member editor: Not stopped: ", "Stopped: claude:reader"), seen


@pytest.mark.parametrize("fault", [None, "stubborn", "silent"])
def test_a_deletion_ends_a_program_without_a_row_first(world, fault) -> None:
    world.start_host()
    own = _run(world)
    _restart(world, row=False)
    if fault:
        setattr(world.host, fault, True)
    operation = world._answer("agent.destroy.preview", {"name": "writer"})["operationId"]
    answer = world._answer("agent.destroy", {"operationId": operation})
    kept = world.app.agents.get("writer") is not None
    seen = world.measure("the deletion", answer=answer, kept=kept)
    assert _alive(own) == [fault is not None] and kept == (fault is not None), seen
    kills = [frame["method"] for frame in world.host.frames].count("terminal.kill")
    assert kills == (fault != "silent"), seen
    if not fault:
        assert answer["ok"], seen
    else:
        said = "Wait a moment, then delete it again." if fault == "silent" else "Not stopped: "
        assert not answer["ok"] and said in answer["cause"], seen


def test_a_reset_that_cannot_look_changes_nothing(world) -> None:
    world.start_host()
    own = _run(world)
    _restart(world, row=False)
    operation = world._answer("agent.reset.preview", {"name": "writer"})["operationId"]
    world.host.silent = True
    answer = world._answer("agent.reset", {"operationId": operation})
    seen = world.measure("the reset", answer=answer)
    assert answer.get("code") == "LIFECYCLE_OPERATION_UNSETTLED" and _alive(own) == [True], seen
    assert answer["error"] == (
        "Nothing was reset. The terminal service cannot be checked. Wait a moment, then reset it again. "
        "If that is still refused, restart the computer."), seen
