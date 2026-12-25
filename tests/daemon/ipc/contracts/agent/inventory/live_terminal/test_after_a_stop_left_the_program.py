"""What a user can do after ``agent.stop`` answered success and the program went on (#2951).

``restart_world`` says which parts are real: the daemon, its rows, the launcher, the
terminal connector, the socket and a real idle process per terminal.  Every case begins the
same way: an earlier daemon left Claude in its terminal, the row says "stopped", the daemon
restarts, and the user stops the Agent.

- Ending a terminal ends its process in this host.  That is the promise of hc, not a
  measurement of it.
- ``checked`` holds, for each start, what ``check_member`` saw in the terminal host and how
  it ended.  A case without it says nothing about a start.
- The direct start comes first: if it is not refused by that check, the others do not count.
- Every case prints its ``MEASURED`` line before it checks anything.
"""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import replace
from typing import Any

import pytest

from mobe.core.app.application.actors import agent_start
from mobe.core.app.application.actors.agent_start import preflight
from mobe.core.app.terminals.client.rpc import HcClient
from mobe.kernel import DaemonRequestError
from tests.daemon.routing.presence import restart_world
from tests.daemon.routing.presence.restart_world import World

ANSWER_SECONDS = 30


class _EndingHost(restart_world.Host):
    """A host in which the end of a terminal ends its program."""

    def _finish(self, address: str, *how: Any) -> None:
        super()._finish(address, *how)
        for program in self.programs:
            if program.pid == self._terminals[address].pid:
                program.kill()
                program.wait()


@pytest.fixture
def checked(monkeypatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    check = preflight.check_member

    class Seeing(HcClient):
        def terminal_list(self, **options: Any) -> Any:
            rows = super().terminal_list(**options)
            seen[-1]["terminals"] = [(row.labels.get("mobe.member"), row.state) for row in rows]
            return rows

    def checking(app: Any, agent: Any, spec: Any, *rest: Any, **options: Any) -> None:
        seen.append({"member": spec.member, "terminals": "not asked", "ended": "passed"})
        try:
            check(app, agent, spec, *rest, **options)
        except DaemonRequestError as error:
            seen[-1]["ended"] = error.code
            raise

    monkeypatch.setattr(preflight, "HcClient", Seeing)
    monkeypatch.setattr(agent_start, "check_member", checking)
    return seen


@pytest.fixture
def world(checked, tmp_path_factory, monkeypatch):
    monkeypatch.setattr(restart_world, "Host", _EndingHost)
    world = World(tmp_path_factory.mktemp("hc"), others=("reader",))
    monkeypatch.setattr(shutil, "which", lambda name: {"claude": world.row.command[0]}.get(name))
    yield world
    world.close()


@pytest.fixture
def left(world, checked):
    """The world after the stop: the program is alive and no row names it."""
    _leave_a_stopped_row(world)
    world.save_the_conversation()
    stopped = world.app.handle("agent.stop", {"name": "writer"})
    _measure(world, checked, "after the stop", stop=stopped)
    assert stopped["ok"] and world.stored() is None and world.programs[0].poll() is None
    return world


def _leave_a_stopped_row(world: World) -> None:
    world.start_host()
    world.run_program_before_the_restart()
    world.app.desired_state.remove_harness("claude", world.agent.actor, "editor")
    world.app.desired_state.upsert_harness(replace(world.row, status="stopped"))
    world.reopen()
    world.restart_daemon()
    assert world.stored() == "stopped", "a row that exists keeps its status, so it was removed first"


def _measure(world: World, checked: list[dict[str, Any]], moment: str, **more: Any) -> dict[str, Any]:
    seen = {
        "moment": moment, "oldProgramAlive": world.programs[0].poll() is None, "programs": len(world.programs),
        "alive": [program.poll() is None for program in world.programs], "runningRows": sorted(world.running_rows()),
        "records": world.records() if world.host.socket_alive else "no host", "running": world.running(),
        "stored": world.stored(), "hostStarts": world.host_starts, "checked": checked, **more,
    }
    print("MEASURED", json.dumps(seen, default=str))
    return seen


def _start(world: World, checked: list[dict[str, Any]], moment: str, **who: Any) -> dict[str, Any]:
    begun = time.monotonic()
    answer = world.start_by_hand(**who)
    seconds = round(time.monotonic() - begun, 1)
    seen = _measure(world, checked, moment, answer=answer, seconds=seconds)
    assert checked and seconds < ANSWER_SECONDS, seen
    return seen


def test_a_direct_start_is_refused_by_the_check(left, checked) -> None:
    seen = _start(left, checked, "a direct start")
    assert checked == [
        {"member": "editor", "terminals": [("editor", "live")], "ended": "TERMINAL_STILL_FINISHING"}], seen
    assert seen["answer"]["code"] == "TERMINAL_STILL_FINISHING", seen
    assert seen["oldProgramAlive"] and seen["programs"] == 1, seen


def test_a_start_after_the_end_of_that_terminal(left, checked) -> None:
    HcClient(left.endpoint).terminal_kill(left.terminal)
    ended = _measure(left, checked, "the terminal was ended")
    seen = _start(left, checked, "a start after that")
    assert not ended["oldProgramAlive"], ended
    assert seen["answer"]["ok"] and seen["running"] and seen["programs"] == 2, seen


def test_a_start_after_a_restart_of_the_computer(left, checked) -> None:
    left.leave_only_the_socket_file()
    left.programs[0].kill()
    left.programs[0].wait()
    left.reopen()
    left.restart_daemon()
    seen = _start(left, checked, "a start after the restart")
    assert not seen["oldProgramAlive"] and seen["hostStarts"] == 1, seen
    assert seen["answer"]["ok"] and seen["running"] and seen["programs"] == 2, seen


def test_a_start_after_the_start_of_another_agent(left, checked) -> None:
    other = _start(left, checked, "another Agent was started", name="reader", member="reader")
    seen = _start(left, checked, "a start after that")
    assert other["answer"]["ok"] and not other["oldProgramAlive"], other
    assert seen["answer"]["ok"] and seen["running"] and seen["programs"] == 3, seen
    assert seen["alive"] == [False, True, True] and seen["runningRows"] == ["claude:editor", "claude:reader"], seen


def test_a_daemon_restart_with_another_running_agent_leaves_no_such_program(world, checked) -> None:
    """The restore of the other Agent connects to the host; the stop finds no program that went on."""
    world.add_agent("reader")
    _leave_a_stopped_row(world)
    world.wait(lambda: "claude:reader" in world.running_rows())
    seen = _measure(world, checked, "the other Agent was restored, before any stop")
    assert seen["alive"] == [False, True] and seen["runningRows"] == ["claude:reader"], seen


def test_a_refused_start_first_and_then_another_agent(left, checked) -> None:
    """What a user is likely to do: start the same Agent twice, be refused, then start another one."""
    refused = [_start(left, checked, f"refused start {number}") for number in (1, 2)]
    other = _start(left, checked, "another Agent was started", name="reader", member="reader")
    seen = _start(left, checked, "a start after that")
    assert [step["answer"]["code"] for step in refused] == ["TERMINAL_STILL_FINISHING"] * 2, refused
    assert refused[-1]["oldProgramAlive"], refused
    assert other["answer"]["ok"] and not other["oldProgramAlive"], other
    assert seen["answer"]["ok"] and seen["alive"] == [False, True, True], seen
    assert seen["runningRows"] == ["claude:editor", "claude:reader"], seen


def test_another_running_agent_is_stopped_and_started(world, checked) -> None:
    """The other Agent runs before the program is left, so the daemon is connected to the host already."""
    world.start_host()
    world.reopen()
    world.restart_daemon()
    world.app.handle("agent.stop", {"name": "writer"})
    first = world.start_by_hand(name="reader", member="reader")
    assert first["ok"] and world.running_rows() == {"claude:reader"}, first
    world.run_program_before_the_restart()
    old = world.programs[-1]
    world.app.desired_state.remove_harness("claude", world.agent.actor, "editor")
    world.app.desired_state.upsert_harness(replace(world.row, status="stopped"))
    world.save_the_conversation()

    def alive(moment: str, answer: dict[str, Any]) -> bool:
        _measure(world, checked, moment, answer=answer, leftProgramAlive=old.poll() is None)
        return old.poll() is None

    stopped = world._answer("agent.stop", {"name": "writer"})
    assert alive("the first Agent was stopped", stopped) and stopped["ok"]
    refused = _start(world, checked, "refused start")
    assert refused["answer"].get("code") == "TERMINAL_STILL_FINISHING" and old.poll() is None, refused
    after_stop = alive("the other Agent was stopped", world._answer("agent.stop", {"name": "reader"}))
    after_start = alive("the other Agent was started", world.start_by_hand(name="reader", member="reader"))
    seen = _start(world, checked, "a start after that")
    print("MEASURED", json.dumps({"left program alive": {"after the stop": after_stop, "after the start": after_start}}))
    assert not after_start and seen["answer"]["ok"], seen
    assert seen["runningRows"] == ["claude:editor", "claude:reader"], seen
