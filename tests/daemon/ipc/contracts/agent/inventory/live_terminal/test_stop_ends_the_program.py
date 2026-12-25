"""``agent.stop`` ends a program that this daemon does not look after, or says it could not (#2951).

Each case puts live programs into the terminal host as an earlier daemon left them, writes the
row it needs and restarts the daemon.  ``restart_world`` says which parts are real.

- A program counts as the Agent's own by the Agent id and member name mobe wrote on its
  terminal, with the host id and launch id.  Its process number and birth time serve to see
  that this very process ended.  When one is missing or differs, nothing is ended.
- The program of an Agent id that is no longer registered belongs to nobody here: a new Agent
  of the same name must not end it.  It goes on, and this answer does not mention it.
- ``END_SECONDS`` is the only wait a stop gained; ``waits`` counts it.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest

from mobe.core.app.terminals import member_end, members
from mobe.core.app.terminals.client.rpc import HcClient
from mobe.core.app.terminals.supervisor.naming import member_terminal_labels, member_terminal_name
from mobe.kernel import DaemonRequestError
from tests.daemon.routing.presence.restart_world import World

ROLES = {"claude": ("tui",), "pi": ("tui",), "codex": ("app-server", "tui")}


@pytest.fixture(autouse=True)
def waits(monkeypatch) -> list[Any]:
    monkeypatch.setattr(member_end, "END_SECONDS", 1.0)
    counted: list[Any] = []
    wait = member_end._wait_until_ended
    monkeypatch.setattr(member_end, "_wait_until_ended", lambda *args: (counted.append(args), wait(*args))[1])
    return counted


def _run(world: World, *, harness: str = "claude", member: str = "editor", agent_id: str | None = None,
         without: str | None = None) -> list[Any]:
    """Live programs of one launch, one per terminal of that kind of Agent."""
    launch, before = uuid4().hex, len(world.programs)
    for role in ROLES[harness]:
        identity = agent_id or world.agent.agent_id, member, role
        labels = {**member_terminal_labels(*identity, "digest"), "mobe.launch_id": launch}
        world.terminal = HcClient(world.endpoint).terminal_run(
            [harness], labels=labels, name=member_terminal_name(*identity)).address
        world.host._terminals[world.terminal].labels.pop(without, None)
    return world.programs[before:]


def _restart(world: World, *, harness: str = "claude", row: bool = True) -> None:
    """The next daemon over a row saved as stopped, or over none; a row that exists would keep its status."""
    world.app.desired_state.remove_harness("claude", world.agent.actor, "editor")
    if row:
        world.app.desired_state.upsert_harness(replace(world.row, harness=harness, status="stopped"))
    world.reopen()
    world.restart_daemon()
    assert world.stored() == ("stopped" if row else None)


def _stop(world: World, **more: Any) -> dict[str, Any]:
    return world._answer("agent.stop", {"name": "writer", **more})


def _alive(programs: list[Any]) -> list[bool]:
    return [program.poll() is None for program in programs]


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
def test_a_stop_ends_the_program_of_a_stopped_row(world, harness) -> None:
    world.start_host()
    own, other = _run(world, harness=harness), _run(world, agent_id="another-agent")
    _restart(world, harness=harness)
    answer = _stop(world)
    seen = world.measure("the stop", answer=answer, own=_alive(own), other=_alive(other))
    assert not any(_alive(own)), seen
    assert answer["ok"] and answer["endedPrograms"] == ["editor"], seen
    assert _alive(other) == [True] and world.stored() is None, seen


def test_a_start_after_that_stop_runs(world, checked) -> None:
    world.start_host()
    own = _run(world)
    _restart(world)
    world.save_the_conversation()
    stopped = _stop(world)
    assert _alive(own) == [False], stopped
    assert stopped["ok"], stopped
    answer = world.start_by_hand()
    seen = world.measure("a start after the stop", answer=answer, checked=checked)
    assert checked and checked[-1]["ended"] == "passed", seen
    assert answer["ok"] and world.running(), seen


@pytest.mark.parametrize("fault", ["no launch id", "no process number", "another birth time", "silent"])
def test_what_cannot_be_matched_is_not_ended(world, monkeypatch, fault) -> None:
    world.start_host()
    own = _run(world, without="mobe.launch_id" if fault == "no launch id" else None)
    _restart(world)
    if fault == "no process number":
        world.host._terminals[world.terminal].pid = None
    elif fault == "another birth time":
        births = iter(range(1000))
        monkeypatch.setattr(member_end, "process_birth_identity", lambda _pid: f"proc:{next(births)}")
    world.host.silent = fault == "silent"
    answer = _stop(world)
    seen = world.measure(f"the stop, {fault}", answer=answer)
    assert answer.get("code") == "HARNESS_IO_FAILED" and answer["error"].startswith(
        "Agent writer, member editor: Not stopped: "), seen
    assert "stop it again" in answer["error"], seen
    assert _alive(own) == [True] and world.stored() == "stopped", seen


def test_a_program_that_does_not_end_keeps_the_row_and_a_start_says_what_to_do(world, checked) -> None:
    world.start_host()
    own = _run(world)
    _restart(world)
    world.host.stubborn = True
    answer = _stop(world)
    started = world.start_by_hand()
    seen = world.measure("the program goes on", answer=answer, started=started)
    assert answer.get("code") == "HARNESS_IO_FAILED" and str(own[0].pid) in answer["error"], seen
    assert _alive(own) == [True] and world.stored() == "stopped", seen
    assert checked and started.get("code") == "TERMINAL_STILL_FINISHING", seen
    assert "'mobe agent stop writer'" in started["error"], seen
    world.host.stubborn = False
    assert _stop(world)["ok"] and _alive(own) == [False] and world.stored() is None


def test_a_program_the_host_forgot_is_not_called_ended(world) -> None:
    world.start_host()
    own = _run(world)
    _restart(world)
    world.host.forgets = True
    answers = [_stop(world), _stop(world)]
    seen = world.measure("the host lists nothing, the program is alive", answers=answers)
    assert [answer.get("code") for answer in answers] == ["HARNESS_IO_FAILED"] * 2, seen
    assert _alive(own) == [True] and world.stored() == "stopped", seen
    own[0].kill()
    own[0].wait()
    assert _stop(world)["ok"] and world.stored() is None


@pytest.mark.parametrize("every", [False, True])
def test_a_stop_finds_a_program_without_a_row(world, every) -> None:
    world.start_host()
    own, old = _run(world), _run(world, agent_id="the-id-before")
    _restart(world, row=False)

    def stop() -> dict[str, Any]:
        return world.app.lifecycle_down({"all": True, "agentsOnly": True}) if every else _stop(world)

    first, second = stop(), stop()
    seen = world.measure("two stops without a row", first=first, second=second, own=_alive(own), old=_alive(old))
    assert _alive(own) == [False], seen
    assert first["ok"] and first["endedPrograms"] == ["editor"], seen
    assert second == {"ok": True, "removed": []} and _alive(old) == [True], seen


def test_a_start_under_way_is_not_a_program_without_a_row(world, monkeypatch) -> None:
    world.start_host()
    own = _run(world)
    _restart(world, row=False)
    monkeypatch.setattr(world.app._harnesses.actor, "has_inflight_start", lambda actor: actor == world.agent.actor)
    answer = _stop(world)
    assert "endedPrograms" not in answer and _alive(own) == [True], answer


def test_only_the_asked_member_is_ended(world) -> None:
    world.start_host()
    own, second = _run(world), _run(world, member="second")
    _restart(world)
    end = member_end.end_member_program(world.app, world.agent.agent_id, "editor")
    assert end.problem is None and end.ended == 1
    assert _alive(own) == [False] and _alive(second) == [True]


@pytest.mark.parametrize("host", ["none", "only its socket file", "running"])
def test_a_plain_stop_neither_waits_nor_starts_the_host(world, waits, host) -> None:
    if host != "none":
        world.start_host()
    if host == "only its socket file":
        world.leave_only_the_socket_file()
    _restart(world)
    begun = time.monotonic()
    answer = _stop(world)
    seconds = time.monotonic() - begun
    seen = world.measure("a plain stop", answer=answer, seconds=seconds, host=host)
    assert answer == {"ok": True, "removed": ["claude:writer"]} and world.stored() is None, seen
    assert waits == [] and world.host_starts == 0 and seconds < 2, seen


def test_a_deletion_does_not_go_on_beside_the_program(world) -> None:
    world.start_host()
    own = _run(world)
    _restart(world)
    world.host.stubborn = True
    operation = world.app.handle("agent.destroy.preview", {"name": "writer"})["operationId"]
    with pytest.raises(DaemonRequestError) as refused:
        world.app.handle("agent.destroy", {"operationId": operation})
    assert str(refused.value.__cause__).startswith(f"Not stopped: process {own[0].pid} is still running")
    assert _alive(own) == [True] and world.stored() == "stopped"


@pytest.mark.parametrize("later", ["readable", "never"])
def test_a_failed_start_leaves_no_program_unnoticed(world, monkeypatch, later) -> None:
    """The terminal was made, then the host could not be read (Codex review of the terminal connector)."""
    world.start_host()
    _restart(world, row=False)
    supervisor = members.member_supervisor(world.app)
    read = supervisor.member_roles_snapshot
    blind: list[Any] = []

    def snapshot(keys: Any) -> Any:
        if world.programs and (later == "never" or not blind):
            blind.append(keys)
            return None
        return read(keys)

    monkeypatch.setattr(supervisor, "member_roles_snapshot", snapshot)
    answer = world.start_by_hand()
    seen = world.measure("a start that lost sight of its terminal", answer=answer)
    logged = [event for event in world.events if event[0] == "member.terminal.left_running"]
    assert blind and _alive(world.programs[:1]) == [later == "never"], seen
    assert bool(logged) == (later == "never"), seen


@pytest.mark.parametrize("stopped", ["a row", "nothing"])
def test_a_host_that_cannot_be_read_does_not_undo_a_stop(world, stopped) -> None:
    """The row has no program; only the look for programs without a row fails."""
    world.start_host()
    _restart(world, row=stopped == "a row")
    supervisor = members.member_supervisor(world.app)
    supervisor.unclaimed_members = lambda _agent_id: None
    answer = _stop(world)
    seen = world.measure("the last look failed", answer=answer)
    assert any(event[0] == "member.terminal.unreadable" for event in world.events), seen
    if stopped == "a row":
        assert answer["ok"] and answer["removed"] == ["claude:writer"] and world.stored() is None, seen
        assert len(answer["warnings"]) == 1 and "stop it again" in answer["warnings"][0], seen
    else:
        assert answer.get("code") == "HARNESS_IO_FAILED" and answer["error"].startswith("Not stopped: "), seen


def test_a_stop_of_all_goes_on_after_one_it_cannot_confirm(world) -> None:
    world.start_host()
    own = _run(world, without="mobe.launch_id")
    other = _run(world, member="reader", agent_id=world.app.agents.require("reader").agent_id)
    world.app.desired_state.upsert_harness(replace(world.row, name="reader", member="reader", status="stopped"))
    _restart(world)
    with pytest.raises(DaemonRequestError) as refused:
        world.app.lifecycle_down({"all": True, "agentsOnly": True})
    rows = {row.name for row in world.app.desired_state.load().harnesses}
    seen = world.measure("stop all", refused=str(refused.value), rows=rows)
    assert refused.value.code == "HARNESS_IO_FAILED" and rows == {"writer"}, seen
    assert _alive(own) == [True] and _alive(other) == [False], seen
    assert "Stopped: claude:reader" in str(refused.value), seen
    assert "Agent writer, member editor: Not stopped: " in str(refused.value), seen
    assert "Agent reader" not in str(refused.value), seen


def test_the_refusal_names_the_member_without_a_row(world) -> None:
    """The row is stopped; the program of another member has no row and cannot be matched."""
    world.start_host()
    second = _run(world, member="second", without="mobe.launch_id")
    _restart(world)
    answer = _stop(world)
    seen = world.measure("one stopped, one not confirmed", answer=answer)
    assert answer.get("code") == "HARNESS_IO_FAILED" and world.stored() is None, seen
    assert answer["error"].startswith("Stopped: claude:writer. Agent writer, member second: Not stopped: "), seen
    assert _alive(second) == [True], seen


@pytest.mark.parametrize("ends", [True, False])
def test_a_reset_ends_the_program_first_or_changes_nothing(world, ends) -> None:
    world.start_host()
    own = _run(world)
    _restart(world)
    world.host.stubborn = not ends
    operation = world._answer("agent.reset.preview", {"name": "writer"})["operationId"]
    answer = world._answer("agent.reset", {"operationId": operation})
    seen = world.measure("the reset", answer=answer)
    assert _alive(own) == [not ends] and world.stored() == (None if ends else "stopped"), seen
    assert answer["ok"] == ends, seen
    if not ends:
        assert answer["code"] == "LIFECYCLE_OPERATION_UNSETTLED", seen
        assert answer["error"].startswith("Nothing was reset. "), seen


@pytest.mark.parametrize("fault", ["stubborn", "silent"])
def test_a_stop_of_all_waits_once_for_all(world, monkeypatch, fault) -> None:
    """Three programs do not add up to three waits, nor three tries to start a host that does not answer."""
    world.start_host()
    reader = world.app.agents.require("reader").agent_id
    programs = [*_run(world), *_run(world, member="reader", agent_id=reader), *_run(world, member="aide", agent_id=reader)]
    for member in ("reader", "aide"):
        world.app.desired_state.upsert_harness(replace(world.row, name="reader", member=member, status="stopped"))
    _restart(world)
    supervisor = members.member_supervisor(world.app)
    start, starts = supervisor.ensure_running, []
    monkeypatch.setattr(supervisor, "ensure_running", lambda *args, **more: (starts.append(1), start(*args, **more))[1])
    setattr(world.host, fault, True)
    begun = time.monotonic()
    with pytest.raises(DaemonRequestError) as refused:
        world.app.lifecycle_down({"all": True, "agentsOnly": True})
    seconds, text = round(time.monotonic() - begun, 1), str(refused.value)
    seen = world.measure("stop all", refused=text, seconds=seconds, hostTries=len(starts))
    assert _alive(programs) == [True] * 3 and len(world.app.desired_state.load().harnesses) == 3, seen
    assert text.count("Not stopped: ") == 3 and "member aide" in text and "member editor" in text, seen
    assert len(starts) == (1 if fault == "silent" else 0), seen
    assert seconds < (8 if fault == "silent" else 2), seen
