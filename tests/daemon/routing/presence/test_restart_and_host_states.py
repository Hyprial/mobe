"""Which Agents run after a daemon restart, for each state of the terminal host (#2853).

``restart_world`` says which parts are real.  An Agent that ran is started again
with its session; one the user stopped or deleted is not.  A restart of the
computer leaves no terminal host (``absent``), a host may take some seconds to
answer (``starting``), or it answers and has no terminal (``empty``, the control).

- The host is started once in a round, for all Agents together, and only after the
  daemon serves.
- While the host answers, nothing waits for it: the restore does not ask the
  separate question whether it answers, and starts no host.
- Every case prints its ``MEASURED`` lines before it checks anything (use ``-rA``
  to see them in a pass).
"""

from __future__ import annotations

import shutil
import time
from threading import Thread

import pytest

from tests.daemon.terminals.fake_hc.server import _FakeError

from .restart_world import SETTLE_SECONDS, World, stand_in_for_the_codex_pair

HOST_STATES = ("absent", "starting", "empty")
PROGRAMS = ("claude", "pi", "codex")


@pytest.fixture
def make_world(tmp_path_factory, monkeypatch):
    built: list[World] = []

    def make(member: str = "editor", harness: str = "claude", others: tuple[str, ...] = ()) -> World:
        world = World(tmp_path_factory.mktemp("hc"), member, harness, others)
        built.append(world)
        stand_in_for_the_codex_pair(monkeypatch, world)
        return world

    yield make
    for world in built:
        world.close()


def _run_once(world: World) -> None:
    """The Agent runs because a daemon restored it; that is where the case begins."""
    world.start_host()
    world.restart_daemon(watch=True)
    assert world.running() and world.stored() == "running", world.measure("before the case")


def _delete(world: World) -> None:
    preview = world.app.handle("agent.destroy.preview", {"name": "writer"})
    world.app.handle("agent.destroy", {"operationId": preview["operationId"]})


@pytest.mark.parametrize("harness", PROGRAMS)
@pytest.mark.parametrize("state", HOST_STATES)
def test_an_agent_that_ran_is_started_again(make_world, state, harness) -> None:
    world = make_world(harness=harness)
    world.put_host_in_state(state)
    world.restart_daemon(watch=True)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure(f"Agent ran, host {state}")
    assert seen["starts"] == 1, seen
    assert world.session in world.starts()[0], seen
    assert seen["running"], seen
    assert "startupFailure" not in seen["agentList"][0], seen
    assert seen["hostStarts"] == (0 if state == "empty" else 1), seen
    assert world.starts_before_serving == 0, seen


@pytest.mark.parametrize("end", ["stopped", "deleted"])
@pytest.mark.parametrize("state", HOST_STATES)
def test_an_agent_the_user_stopped_or_deleted_is_not_started(make_world, state, end) -> None:
    world = make_world()
    _run_once(world)
    if end == "stopped":
        world.app.handle("agent.stop", {"name": "writer"})
    else:
        _delete(world)
    world.reopen()
    world.put_host_in_state(state)
    world.restart_daemon()
    seen = world.measure(f"Agent {end} by the user, host {state}")
    assert seen["starts"] == 0 and not seen["running"], seen
    assert seen["hostStarts"] == 0, seen


def test_a_stopped_agent_starts_by_hand_after_a_power_cut(make_world, monkeypatch) -> None:
    """The host left its socket file behind; nothing was restored, so nothing started a host.

    The stop removed the saved command, so the daemon looks for the program again: it finds this world's own.

    The check that refused is the same for every program.  A new start of Codex asks
    for a sign-in and one of Pi for an approval, which this world does not have.
    """
    world = make_world()
    monkeypatch.setattr(shutil, "which", lambda name: {"claude": world.row.command[0]}[name])
    _run_once(world)
    world.save_the_conversation()
    world.app.handle("agent.stop", {"name": "writer"})
    world.leave_only_the_socket_file()
    world.reopen()
    world.restart_daemon()
    answer = world.start_by_hand()
    world.wait(world.running)
    seen = world.measure("a start by hand, the socket file is old", answer=answer)
    assert answer["ok"] and seen["running"] and seen["hostStarts"] == 1, seen


def test_the_host_is_started_once_for_several_agents(make_world) -> None:
    world = make_world(others=("second", "third"))
    rows = {f"claude:{world.member}", world.add_agent("second"), world.add_agent("third")}
    world.put_host_in_state("absent")
    world.restart_daemon()
    world.wait(lambda: world.running_rows() == rows)
    seen = world.measure("three Agents ran, host absent", rows=sorted(world.running_rows()))
    assert world.running_rows() == rows, seen
    assert seen["hostStarts"] == 1, seen


def test_a_host_that_answers_is_not_asked_more_and_not_waited_for(make_world) -> None:
    world = make_world()
    _run_once(world)
    world.reopen()
    world.host_starts = 0
    supervisor = world.app._member_terminal_supervisor
    read = supervisor.member_roles_snapshot
    questions: list[int] = []

    def member_roles_snapshot(keys):
        questions.append(len(keys))
        return read(keys)

    supervisor.member_roles_snapshot = member_roles_snapshot
    world.restart_daemon(watch=True)
    seen = world.measure("daemon restarted, program still runs", questions=questions)
    assert seen["running"] and seen["starts"] == 0 and seen["hostStarts"] == 0, seen
    assert questions and 0 not in questions, seen


def test_an_agent_without_a_terminal_does_not_wait_for_the_host(make_world) -> None:
    world = make_world(others=("background",))
    background = world.add_agent("background", headless=True)
    world.put_host_in_state("empty")
    world.host.silent = True
    world.app._start_runtime()
    decided: list[str] = []
    decide = world.app._harnesses.decide_restore

    def decide_restore(settlement_id, key, spec, *, error=None):
        decided.append(key)
        return decide(settlement_id, key, spec, error=error)

    world.app._harnesses.decide_restore = decide_restore
    world.begin_restart()
    assert world.wait(lambda: background in decided), decided
    assert decided == [background]
    world.host.silent = False
    world.end_restart()
    assert f"claude:{world.member}" in decided


def test_a_stop_by_the_user_wins_over_the_wait(make_world) -> None:
    world = make_world()
    world.put_host_in_state("absent")
    world.host_can_start = False
    world.begin_restart()
    assert world.wait(lambda: world.host_starts == 1), world.measure("the wait has not begun")
    assert world.app.handle("agent.stop", {"name": "writer"})["ok"]
    world.end_restart(seconds=30)
    world.start_host()
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("stopped by the user during the wait")
    assert seen["starts"] == 0 and not seen["running"] and seen["stored"] != "running", seen
    assert "startupFailure" not in seen["agentList"][0], seen


def test_a_daemon_that_stops_during_the_wait_starts_nothing(make_world) -> None:
    world = make_world()
    world.put_host_in_state("absent")
    world.host_is_installed.clear()
    world.begin_restart()
    time.sleep(SETTLE_SECONDS)
    world.app.stop_event.set()
    world.host_is_installed.set()
    world.app._restore_thread.join(30)
    time.sleep(SETTLE_SECONDS)
    assert not world.app._restore_thread.is_alive(), world.events
    assert world.host_starts == 0 and not world.starts(), world.events
    assert world.stored() == "running", world.events


def test_a_daemon_that_stops_between_installation_and_start_starts_nothing(make_world) -> None:
    world = make_world()
    world.put_host_in_state("absent")
    supervisor = world.app._member_terminal_supervisor
    install = supervisor._acquirer
    asked: list[None] = []

    def installed_when_the_stop_begins():
        path = install()
        asked.append(None)
        if len(asked) == 2:
            world.app.stop_event.set()
        return path

    supervisor._acquirer = installed_when_the_stop_begins
    world.begin_restart()
    world.app._restore_thread.join(30)
    time.sleep(SETTLE_SECONDS)
    assert world.app.stop_event.is_set() and len(asked) == 2, world.events
    assert world.host_starts == 0 and not world.starts(), world.events


def _nothing_was_started_and_the_next_daemon_restores(world: World) -> None:
    seen = world.measure("the daemon began to stop before the terminal was run", folders=world.prepared_folders())
    assert seen["starts"] == 0 and not seen["running"] and not world.prepared_folders(), seen
    assert seen["stored"] == "running", seen
    world.reopen()
    world.restart_daemon(watch=True)
    seen = world.measure("the next daemon")
    assert seen["running"] and seen["starts"] == 1, seen


@pytest.mark.parametrize("closed", [False, True])
@pytest.mark.parametrize("harness", PROGRAMS)
def test_a_daemon_that_stops_while_a_restore_waits_for_the_host_starts_nothing(make_world, harness, closed) -> None:
    """The next daemon restores only what is stored as running, so the refused start must not count as a failure."""
    world = make_world(harness=harness)
    world.put_host_in_state("empty")
    with world.stop_while_a_terminal_waits(closed=closed):
        world.begin_restart()
    world.app._restore_thread.join(30)
    _nothing_was_started_and_the_next_daemon_restores(world)


@pytest.mark.parametrize("harness", PROGRAMS)
def test_a_daemon_that_stops_while_a_restore_waits_for_the_installation_loses_no_agent(make_world, harness) -> None:
    """The host went away, so the start waits for the installation, and the stop cancels that."""
    world = make_world(harness=harness)
    world.put_host_in_state("empty")
    supervisor = world.app._member_terminal_supervisor
    with supervisor._lifecycle_lock:
        world.begin_restart()
        assert world.wait(lambda: supervisor._pending_launches == 1), world.measure("no terminal waits for the host")
        world._end_host()
        world.host_is_installed.clear()
    assert world.wait(lambda: supervisor._acquire_future is not None and not supervisor._acquire_future.done()), \
        world.measure("no start waits for the installation")
    world.app.stop_event.set()
    supervisor.close_for_daemon_shutdown()
    world.wait_until_the_start_is_settled()
    world.app._restore_thread.join(30)
    world.host_is_installed.set()
    _nothing_was_started_and_the_next_daemon_restores(world)


def test_a_host_that_goes_away_before_the_stop_is_not_started_again(make_world) -> None:
    world = make_world()
    world.put_host_in_state("empty")
    with world.stop_while_a_terminal_waits():
        world.begin_restart()
        world.wait(lambda: world.app._member_terminal_supervisor._pending_launches == 1)
        world._end_host()
    world.app._restore_thread.join(30)
    seen = world.measure("the host went away, then the daemon began to stop")
    assert seen["hostStarts"] == 0, seen
    _nothing_was_started_and_the_next_daemon_restores(world)


def test_a_restore_that_failed_before_the_stop_stays_failed(make_world) -> None:
    world = make_world()
    world.put_host_in_state("empty")

    def refuse(_params):
        raise _FakeError("invalid_params", "this program cannot be run")

    world.host._terminal_run = refuse
    world.restart_daemon()
    assert world.wait(lambda: world.stored() == "failed"), world.measure("the failure was not saved")
    world.app.stop_event.set()
    world.reopen()
    world.put_host_in_state("empty")
    world.restart_daemon()
    seen = world.measure("the daemon after a real failure")
    assert seen["stored"] == "failed" and not seen["running"] and seen["starts"] == 0, seen


def test_a_daemon_that_stops_between_the_two_programs_of_codex_leaves_none(make_world) -> None:
    world = make_world(harness="codex")
    world.put_host_in_state("empty")
    supervisor = world.app._member_terminal_supervisor
    ensure = supervisor.ensure_running

    def stops_before_the_second(**options):
        client = ensure(**options)
        if world.starts():
            world.app.stop_event.set()
        return client

    supervisor.ensure_running = stops_before_the_second
    world.begin_restart()
    assert world.wait(world.app.stop_event.is_set), world.measure("the second program was not asked for")
    world.wait_until_the_start_is_settled()
    world.app._restore_thread.join(30)
    run = [frame["params"]["labels"]["mobe.role"] for frame in tuple(world.host.frames) if frame["method"] == "terminal.run"]
    left = world.records() if world.host.socket_alive else []
    seen = world.measure("stopped between the two programs", run=run, left=left, folders=world.prepared_folders())
    assert run == ["app-server"] and not left, seen
    assert not world.prepared_folders() and seen["stored"] == "running", seen


def _stopped_by_the_user(make_world, monkeypatch, host: str) -> World:
    """The next start by hand is an ordinary one, because no restore stands for the Agent."""
    world = make_world()
    monkeypatch.setattr(shutil, "which", lambda name: {"claude": world.row.command[0]}[name])
    _run_once(world)
    world.save_the_conversation()
    world.app.handle("agent.stop", {"name": "writer"})
    world.reopen()
    world.restart_daemon()
    world.put_host_in_state(host)
    return world


def test_a_daemon_that_stops_while_a_start_by_hand_waits_for_the_host_starts_nothing(make_world, monkeypatch) -> None:
    """The host runs: without one, the start itself brings it up first, and that needs the lock this case holds."""
    world = _stopped_by_the_user(make_world, monkeypatch, "empty")
    answers: list[dict] = []
    start = Thread(target=lambda: answers.append(world.start_by_hand()))
    with world.stop_while_a_terminal_waits():
        start.start()
    start.join(30)
    seen = world.measure("a start by hand while the daemon stops", folders=world.prepared_folders())
    assert answers and not answers[0]["ok"], seen
    assert seen["starts"] == 0 and seen["stored"] != "running" and not world.prepared_folders(), seen


def test_a_daemon_that_stops_while_a_start_by_hand_waits_for_the_installation_starts_no_host(make_world, monkeypatch) -> None:
    world = _stopped_by_the_user(make_world, monkeypatch, "absent")
    world.host_is_installed.clear()
    supervisor = world.app._member_terminal_supervisor
    answers: list[dict] = []
    start = Thread(target=lambda: answers.append(world.start_by_hand()))
    start.start()
    assert world.wait(lambda: supervisor._acquire_future is not None and not supervisor._acquire_future.done()), \
        world.measure("no start waits for the installation")
    world.app.stop_event.set()
    world.host_is_installed.set()
    world.wait_until_the_start_is_settled()
    start.join(30)
    seen = world.measure("the installation ended after the daemon began to stop")
    assert answers and not answers[0]["ok"], seen
    assert seen["hostStarts"] == 0 and seen["starts"] == 0, seen


def test_a_stop_does_not_wait_for_the_installation(make_world) -> None:
    """The installation blocks until the case releases it; the stop must be over before."""
    world = make_world()
    world.put_host_in_state("absent")
    world.host_is_installed.clear()
    supervisor = world.app._member_terminal_supervisor
    close = supervisor.close_for_daemon_shutdown
    waited: list[float] = []

    def timed_close() -> None:
        begun = time.monotonic()
        close()
        waited.append(round(time.monotonic() - begun, 2))

    supervisor.close_for_daemon_shutdown = timed_close
    world.begin_restart()
    assert world.wait(lambda: supervisor._acquire_future is not None), world.events
    begun = time.monotonic()
    world.app.stop_event.set()
    world.reopen()
    whole = round(time.monotonic() - begun, 2)
    print("MEASURED", {"moment": "stop while hc is being installed", "supervisorCloseSeconds": waited,
                       "wholeStopAndNextDaemonSeconds": whole, "installationBlocked": not world.host_is_installed.is_set()})
    assert len(waited) == 1 and waited[0] < 5 and whole < 30, (waited, whole)


def test_a_slow_installation_is_waited_for(make_world) -> None:
    world = make_world()
    world.put_host_in_state("absent")
    world.app._member_terminal_supervisor._acquire_timeout = 0.5
    world.host_is_installed.clear()
    world.begin_restart()
    time.sleep(SETTLE_SECONDS)
    world.host_is_installed.set()
    world.end_restart()
    world.wait(world.running)
    seen = world.measure("hc installed after some seconds")
    assert seen["running"] and seen["starts"] == 1 and seen["hostStarts"] == 1, seen
