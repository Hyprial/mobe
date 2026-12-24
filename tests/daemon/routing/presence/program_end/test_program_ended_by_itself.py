"""An Agent whose program ended by itself: after which daemon restart does it come back (#2853)?

At a shutdown of the computer the programs often end some time before the daemon,
and nothing tells such an end from one the user wanted.  So the end counts only
after the daemon ran on for a while (``END_IS_FINAL_SECONDS``).  An Agent whose
program ended later than that, or while no daemon ran, is started again.  What the
user stopped or deleted through mobe stays away, no matter how its program ended.

``restart_world`` says which parts are real.  Every case prints ``MEASURED`` lines
before it checks anything (use ``-rA`` to see them in a pass).
"""

from __future__ import annotations

import time

import pytest

from mobe.core.app.terminals import members

from ..restart_world import SETTLE_SECONDS, World, stand_in_for_the_codex_pair

PROGRAMS = ("claude", "pi", "codex")
SOON = 0.3
NEVER = 600.0


@pytest.fixture
def make_world(tmp_path_factory, monkeypatch):
    built: list[World] = []

    def make(harness: str = "claude", *, final_after: float = NEVER) -> World:
        monkeypatch.setattr(members, "END_IS_FINAL_SECONDS", final_after, raising=False)
        world = World(tmp_path_factory.mktemp("hc"), "editor", harness)
        built.append(world)
        stand_in_for_the_codex_pair(monkeypatch, world)
        world.start_host()
        world.restart_daemon(watch=True)
        assert world.running() and world.stored() == "running", world.measure("before the case")
        return world

    yield make
    for world in built:
        world.close()


def _next_daemon(world: World) -> dict:
    world.app.stop_event.set()
    world.reopen()
    world.restart_daemon(watch=True)
    time.sleep(SETTLE_SECONDS)
    return world.measure("the next daemon has restored")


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
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("ended while no daemon ran")
    assert seen["running"] and seen["stored"] == "running" and seen["starts"] == 1, seen


def test_an_end_the_daemon_outlived_is_final(make_world) -> None:
    world = make_world(final_after=SOON)
    _ended(world)
    time.sleep(SOON + SETTLE_SECONDS)
    seen = _next_daemon(world)
    assert not seen["running"] and seen["stored"] == "stopped" and seen["starts"] == 0, seen


def test_a_daemon_that_was_told_to_stop_no_longer_makes_an_end_final(make_world) -> None:
    world = make_world(final_after=SETTLE_SECONDS)
    _ended(world)
    world.app.stop_event.set()
    time.sleep(2 * SETTLE_SECONDS)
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
    seen = _next_daemon(world)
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
@pytest.mark.parametrize("record", ["ended", "lost"])
def test_every_restart_of_the_computer_brings_the_agent_back(make_world, record, harness) -> None:
    """hc keeps the record of an earlier time; a start that worked removes it."""
    world = make_world(harness)
    for time_ in (1, 2, 3):
        world.app.stop_event.set()
        world.reopen()
        world.end_programs(record)
        world.restart_daemon(watch=True)
        time.sleep(SETTLE_SECONDS)
        seen = world.measure(f"restart {time_}, records {record}", records=world.records())
        assert seen["running"] and seen["stored"] == "running" and seen["starts"] == 1, seen
        assert set(seen["records"]) == {"live"}, seen


@pytest.mark.parametrize("harness", ["claude", "pi"])
@pytest.mark.parametrize("record", ["ended", "lost"])
def test_old_records_that_cannot_be_removed_stop_no_start(make_world, monkeypatch, record, harness) -> None:
    """Codex runs as a pair and is started only after its old pair is gone, as before."""
    world = make_world(harness)
    for time_ in (1, 2, 3):
        world.app.stop_event.set()
        world.reopen()
        world.end_programs(record)

        def refuse(*_args, **_options):
            raise OSError("not removed")

        monkeypatch.setattr(world.app._member_terminal_supervisor, "stop_member_terminal", refuse)
        world.restart_daemon(watch=True)
        time.sleep(SETTLE_SECONDS)
        seen = world.measure(f"restart {time_}, nothing is removed", records=world.records())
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
