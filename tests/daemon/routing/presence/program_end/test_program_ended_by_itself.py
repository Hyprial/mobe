"""An Agent whose program ended by itself: after which daemon restart does it come back (#2853)?

At a shutdown of the computer the programs often end some time before the daemon,
and nothing tells such an end from one the user wanted.  So the end counts only
after the daemon ran on for a while (``END_IS_FINAL_SECONDS``).  An Agent whose
program ended later than that, or while no daemon ran, is started again.  What the
user stopped or deleted through mobe stays away, no matter how its program ended.

``restart_world`` says which parts are real.  Every case prints ``MEASURED`` lines
before it checks anything (use ``-rA`` to see them in a pass).  What must happen is
waited for, with a time limit; a fixed pause only shows that nothing more happens.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from mobe.core.app.terminals import members
from mobe.kernel import write_private_file_atomic

from ..restart_world import SETTLE_SECONDS, World

PROGRAMS = ("claude", "pi", "codex")
SOON = 0.3
NEVER = 600.0


@pytest.fixture
def make_world(tmp_path_factory, monkeypatch):
    built: list[World] = []

    def make(harness: str = "claude", *, final_after: float = NEVER) -> World:
        monkeypatch.setattr(members, "END_IS_FINAL_SECONDS", final_after, raising=False)
        older = set(threading.enumerate())
        world = World(tmp_path_factory.mktemp("hc"), "editor", harness, save_models=True)
        world.older_threads = older
        built.append(world)
        world.start_host()
        world.restart_daemon(watch=True)
        assert world.running() and world.stored() == "running", world.measure("before the case")
        return world

    yield make
    for world in built:
        world.close()


def _next_daemon(world: World, *, back: bool = True) -> dict:
    world.app.stop_event.set()
    world.reopen()
    world.restart_daemon(watch=back)
    return _settled(world, "the next daemon has restored", back=back)


def _settled(world: World, moment: str, *, back: bool = True, records: int | None = None) -> dict:
    """Wait until the Agent is back, its row says so and hc keeps *records* terminals; then see that it stays so."""
    if back:
        world.wait(lambda: world.running() and world.stored() == "running"
                   and (records is None or len(world.records()) == records))
    time.sleep(SETTLE_SECONDS)
    return world.measure(moment, records=None if records is None else world.records())


def _clocks_over(world: World) -> bool:
    """No thread of this case is left that waits to call an end final; another test's thread may still wait."""
    return not any(thread.name == "mobe-terminal-end" for thread in set(threading.enumerate()) - world.older_threads)


def _ended(world: World) -> None:
    world.end_programs()
    assert world.wait(lambda: world.stored() == "stopped"), world.measure("the end was not noticed")


@pytest.mark.parametrize("harness", PROGRAMS)
@pytest.mark.parametrize("seconds", [0.0, 0.1, 0.5, 1.0, 2.0])
def test_a_program_that_ends_shortly_before_the_daemon_comes_back(make_world, seconds, harness) -> None:
    world = make_world(harness)
    world.end_programs()
    time.sleep(seconds)
    seen = _next_daemon(world)
    assert seen["running"] and seen["stored"] == "running" and seen["starts"] == 1, seen
    assert world.session in world.starts()[0], seen


@pytest.mark.parametrize("harness", PROGRAMS)
def test_an_end_the_daemon_had_already_stored_is_taken_back(make_world, harness) -> None:
    world = make_world(harness)
    _ended(world)
    seen = _next_daemon(world)
    assert seen["running"] and seen["stored"] == "running" and seen["starts"] == 1, seen


@pytest.mark.parametrize("harness", PROGRAMS)
def test_a_program_that_ended_while_no_daemon_ran_comes_back(make_world, harness) -> None:
    world = make_world(harness)
    world.app.stop_event.set()
    world.reopen()
    world.end_programs()
    assert world.stored() == "running", world.measure("no daemon noticed it")
    world.restart_daemon(watch=True)
    seen = _settled(world, "ended while no daemon ran")
    assert seen["running"] and seen["stored"] == "running" and seen["starts"] == 1, seen


def test_an_end_the_daemon_outlived_is_final(make_world) -> None:
    world = make_world(final_after=SOON)
    _ended(world)
    assert world.wait(lambda: _clocks_over(world)), world.measure("the end did not become final")
    seen = _next_daemon(world, back=False)
    assert not seen["running"] and seen["stored"] == "stopped" and seen["starts"] == 0, seen


@pytest.mark.parametrize("outlived", [False, True])
def test_a_changed_model_does_not_change_what_an_end_means(make_world, outlived) -> None:
    world = make_world(final_after=SETTLE_SECONDS if outlived else NEVER)
    _ended(world)
    row = next(row for row in world.app.desired_state.load().harnesses if row.member == world.member)
    world.app.desired_state.upsert_harness(world.with_model(row, "group/other"))
    assert world.stored() == "stopped", world.measure("the saved launch was changed")
    if outlived:
        assert world.wait(lambda: _clocks_over(world)), world.measure("the end did not become final")
    seen = _next_daemon(world, back=not outlived)
    assert seen["running"] is not outlived and seen["stored"] == ("stopped" if outlived else "running"), seen


def test_the_clock_also_runs_when_the_binding_cannot_be_released(make_world, monkeypatch) -> None:
    world = make_world(final_after=SOON)
    clocks = []
    confirm = members._confirm_end
    monkeypatch.setattr(members, "_confirm_end", lambda app, token: (app is world.app and clocks.append(token), confirm(app, token)))
    refused = []

    def refuse(*_args, **_options):
        refused.append(None)
        raise OSError("not released")

    with monkeypatch.context() as patch:
        patch.setattr(world.app._agent_liveness, "release", refuse)
        _ended(world)
        assert world.wait(lambda: refused and clocks and _clocks_over(world)), world.measure("the clock", clocks=len(clocks))
    seen = _next_daemon(world, back=False)
    assert not seen["running"] and seen["stored"] == "stopped", seen


def test_an_end_that_cannot_be_stored_as_final_is_tried_again(make_world, monkeypatch) -> None:
    world = make_world(final_after=SOON)
    desired = world.app.desired_state
    confirm, tries = type(desired).confirm_terminal_end, []

    def fails_twice(store, token):
        if store is not desired:
            return confirm(store, token)
        tries.append(token)
        if len(tries) < 3:
            raise OSError("the disk is full")
        return confirm(store, token)

    monkeypatch.setattr(type(desired), "confirm_terminal_end", fails_twice)
    _ended(world)
    assert world.wait(lambda: len(tries) == 3 and _clocks_over(world)), world.measure("the clock", tried=len(tries))
    told = [event for event, _ in world.events if event == "member.terminal.end_not_confirmed"]
    assert len(told) == 1, world.events
    seen = _next_daemon(world, back=False)
    assert not seen["running"] and seen["stored"] == "stopped", seen


def test_a_daemon_that_was_told_to_stop_no_longer_makes_an_end_final(make_world) -> None:
    world = make_world()
    _ended(world)
    world.app.stop_event.set()
    assert world.wait(lambda: _clocks_over(world)), world.measure("the clock did not end with the daemon")
    seen = _next_daemon(world)
    assert seen["running"] and seen["starts"] == 1, seen


def test_a_daemon_that_was_told_to_stop_stores_no_new_end(make_world) -> None:
    world = make_world(final_after=SOON)
    world.app.stop_event.set()
    world.end_programs()
    time.sleep(2 * SETTLE_SECONDS)
    seen = world.measure("the program ended after the daemon was told to stop")
    assert seen["stored"] == "running", seen


@pytest.mark.parametrize("end", ["stopped", "deleted"])
@pytest.mark.parametrize("first", ["the program ended", "the user acted"])
def test_what_was_stopped_or_deleted_through_mobe_stays_away(make_world, first, end) -> None:
    """Also what ends the Agent of a finished task: that is a stop or a deletion through mobe too."""
    world = make_world()
    if first == "the program ended":
        _ended(world)
    if end == "stopped":
        assert world.app.handle("agent.stop", {"name": "writer"})["ok"]
    else:
        preview = world.app.handle("agent.destroy.preview", {"name": "writer"})
        world.app.handle("agent.destroy", {"operationId": preview["operationId"]})
    seen = _next_daemon(world, back=False)
    assert not seen["running"] and seen["stored"] != "running" and seen["starts"] == 0, seen


def test_a_start_by_hand_is_not_touched_when_the_old_end_becomes_final(make_world) -> None:
    world = make_world(final_after=SETTLE_SECONDS)
    world.save_the_conversation()
    _ended(world)
    answer = world.start_by_hand(sessionRef=world.session)
    assert answer["ok"] and world.wait(world.running), world.measure("the start by hand", answer=answer)
    time.sleep(2 * SETTLE_SECONDS)
    seen = world.measure("the old end would be final by now")
    assert seen["running"] and seen["stored"] == "running", seen
    seen = _next_daemon(world)
    assert seen["running"] and seen["stored"] == "running", seen


@pytest.mark.parametrize("harness", PROGRAMS)
@pytest.mark.parametrize("gone", ["before the command", "while it starts"])
def test_a_program_file_that_vanishes_during_a_start_is_named(make_world, monkeypatch, gone, harness) -> None:
    """The file vanishes after preflight. The receiving host may be new if the old one went idle."""
    world = make_world(harness)
    _ended(world)
    if harness == "codex":
        context = world.app._agent_session_domains.agent.prepare_runtime_context(
            "writer", harness, world.row.cwd, None, legacy_reporter=world.app._report_legacy_agent_home)
        assert context is not None
        write_private_file_atomic(
            context.roots.native_root / "auth.json",
            b'{"auth_mode":"apikey","OPENAI_API_KEY":"test-only"}',
            exclusive=True,
        )
    program = Path(world.row.command[0])
    assert program.is_file(), program
    supervisor = world.app._member_terminal_supervisor
    run = supervisor.ensure_running_and_run_terminal
    take = world.host_type._terminal_run
    received = []

    def run_terminal(*args, **options):
        program.unlink(missing_ok=True)
        return run(*args, **options)

    def take_command(host, params):
        received.append(params)
        program.unlink(missing_ok=True)
        host.terminal_run_events = ("finished",)
        return take(host, params)

    before = len(world.starts())
    with monkeypatch.context() as patch:
        if gone == "before the command":
            patch.setattr(supervisor, "ensure_running_and_run_terminal", run_terminal)
        else:
            patch.setattr(world.host_type, "_terminal_run", take_command)
        answer = world.start_by_hand()
        time.sleep(SETTLE_SECONDS)
    seen = world.measure(f"the program file vanished {gone}", answer=answer, received=len(received))
    assert not program.exists(), seen
    assert seen["starts"] - before == (gone == "while it starts"), seen
    if gone == "while it starts":
        assert seen["received"] == 1, seen
    assert not answer["ok"] and f"{harness} binary not found" in answer["error"], seen
    assert not seen["running"] and seen["stored"] != "running", seen


@pytest.mark.parametrize("harness", PROGRAMS)
@pytest.mark.parametrize("record", ["ended", "lost"])
def test_every_restart_of_the_computer_brings_the_agent_back(make_world, record, harness) -> None:
    """hc keeps the record of an earlier time; a start that worked removes it."""
    world = make_world(harness)
    for time_ in (1, 2, 3):
        world.app.stop_event.set()
        world.reopen()
        world.end_programs(record)
        world.restart_daemon(watch=True)
        seen = _settled(world, f"restart {time_}, records {record}", records=1)
        assert seen["running"] and seen["stored"] == "running" and seen["starts"] == 1, seen
        assert set(seen["records"]) == {"live"}, seen


@pytest.mark.parametrize("harness", PROGRAMS)
@pytest.mark.parametrize("record", ["ended", "lost"])
def test_old_records_that_cannot_be_removed_stop_no_start(make_world, monkeypatch, record, harness) -> None:
    world = make_world(harness)
    for time_ in (1, 2, 3):
        world.app.stop_event.set()
        world.reopen()
        world.end_programs(record)

        def refuse(*_args, **_options):
            raise OSError("not removed")

        monkeypatch.setattr(world.app._member_terminal_supervisor, "stop_member_terminal", refuse)
        world.restart_daemon(watch=True)
        seen = _settled(world, f"restart {time_}, nothing is removed", records=time_ + 1)
        assert seen["running"] and seen["starts"] == 1 and len(seen["records"]) == time_ + 1, seen


def test_a_program_that_ends_at_once_is_started_once_by_each_daemon(make_world) -> None:
    world = make_world()
    for _ in range(3):
        _ended(world)
        seen = _next_daemon(world)
        assert seen["running"] and seen["starts"] == 1, seen
    _ended(world)
    time.sleep(2 * SETTLE_SECONDS)
    seen = world.measure("ended again, the same daemon runs on")
    assert not seen["running"] and seen["starts"] == 1, seen
