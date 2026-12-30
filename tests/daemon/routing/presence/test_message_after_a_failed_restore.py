"""An Agent the restore could not bring back, and what brings it back later.

``restart_world`` says which parts are real.  The terminal host cannot be started
during the whole restore round, which is shortened.  After it, two things can be
true when the user acts: the host answers again, or it is still absent but can be
started.  The user sends a message, or starts the Agent by hand.

Until then the Agent list says why the Agent does not run and names the exact
command for it.

Every case prints its ``MEASURED`` lines before it checks anything (use ``-rA`` to
see them in a pass).
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from threading import Timer
from uuid import uuid4

import pytest

from mobe.core.app.application import restore
from mobe.core.app.terminals import HcAcquisitionError, members
from mobe.core.app.terminals.members import launch_resource_token

from .restart_world import SETTLE_SECONDS, World

SHORT_ROUND_SECONDS = 12.0
LONG_ROUND_SECONDS = 600.0
ONE_TRY_SECONDS = 12.0
HOST_LATER = ("answers-again", "still-absent")


@pytest.fixture
def make_world(tmp_path_factory, monkeypatch):
    monkeypatch.setattr(restore, "RESTORE_ROUND_SECONDS", SHORT_ROUND_SECONDS)
    built: list[World] = []

    def make(harness: str, member: str = "editor") -> World:
        world = World(tmp_path_factory.mktemp("hc"), member, harness, save_models=True)
        built.append(world)
        return world

    yield make
    for world in built:
        world.close()


@pytest.fixture
def not_restored(make_world):
    """An Agent of the given program whose restore round is over without a host."""

    def make(harness: str, member: str = "editor") -> World:
        world = make_world(harness, member)
        world.host_can_start = False
        world.restart_daemon()
        seen = world.measure("the round is over, the host never answered")
        assert seen["starts"] == 0 and not seen["running"] and seen["stored"] == "running", seen
        return world

    return make


def _host_later(world: World, state: str) -> None:
    world.host_can_start = True
    if state == "answers-again":
        world.start_host()


@pytest.mark.parametrize(("harness", "member", "command"), [
    ("claude", "editor", "mobe agent start claude --name writer --member editor"),
    ("pi", "editor", "mobe agent start pi --name writer --member editor"),
    ("codex", "editor", "mobe agent start codex --name writer --member editor"),
    ("claude", "writer", "mobe agent start claude --name writer"),
])
def test_the_list_says_why_it_does_not_run_and_how_to_start_it(not_restored, harness, member, command) -> None:
    world = not_restored(harness, member)
    seen = world.measure("reason in the list")
    failure = seen["agentList"][0]["startupFailure"]
    assert failure["code"] == "HARNESS_START_FAILED", seen
    assert "the terminal host did not answer" in failure["message"], seen
    assert f"`{command}`" in failure["message"], seen
    logged = [fields["detail"] for event, fields in world.events if event == "member.terminal.not_restored"]
    assert logged == [failure["message"]], seen
    assert seen["hostStarts"] == 1, seen


def test_the_list_promises_no_try_to_a_member_that_gets_no_messages(make_world) -> None:
    """A message to a member that is not the entry of its cell is refused, so only the command helps."""
    world = make_world("claude")
    world.entry_member = "writer"
    world.host_can_start = False
    world.restart_daemon()
    seen = world.measure("the round is over, another member is the entry")
    message = seen["agentList"][0]["startupFailure"]["message"]
    assert "message" not in message, seen
    assert "`mobe agent start claude --name writer --member editor`" in message, seen
    logged = [fields["detail"] for event, fields in world.events if event == "member.terminal.not_restored"]
    assert logged == [message], seen


def test_an_agent_stopped_afterwards_gives_no_reason_and_is_not_started_by_a_message(not_restored) -> None:
    """The stop took the address of ``editor`` away; mail for the Agent still arrives, and ``editor`` would read it."""
    world = not_restored("claude")
    _host_later(world, "answers-again")
    assert world.app.handle("agent.stop", {"name": "writer"})["ok"]
    answer = world.send("hello", to=world.agent.uri)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("message after a stop by the user", answer=answer)
    assert answer["ok"], seen
    assert seen["starts"] == 0 and not seen["running"] and seen["stored"] != "running", seen
    assert "startupFailure" not in seen["agentList"][0], seen


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
def test_a_message_from_the_time_of_the_wait_is_tried_once_when_the_wait_ends(make_world, harness) -> None:
    world = make_world(harness)
    world.host_can_start = False
    world.begin_restart()
    assert world.wait(lambda: world.host_starts == 1), world.measure("the wait has not begun")
    answer = world.send("hello")
    world.end_restart()
    assert world.wait(lambda: world.host_starts == 2), world.measure("no try after the wait", answer=answer)
    time.sleep(ONE_TRY_SECONDS)
    seen = world.measure("one message during the wait, the host never answers", answer=answer)
    assert seen["hostStarts"] == 2 and seen["starts"] == 0 and not seen["running"], seen
    _host_later(world, "still-absent")
    again = world.send("again")
    world.wait(world.running)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("a new message, the host can start", answer=again)
    assert again["ok"], seen
    assert seen["running"] and seen["starts"] == 1 and seen["hostStarts"] == 3, seen


@pytest.mark.parametrize(("problem", "text"), [
    ("not-installed", "the terminal host is not installed and could not be installed"),
    ("broken", "the terminal host could not be started"),
])
def test_a_host_that_cannot_run_ends_the_wait_at_once_with_its_reason(make_world, monkeypatch, problem, text) -> None:
    monkeypatch.setattr(restore, "RESTORE_ROUND_SECONDS", LONG_ROUND_SECONDS)
    world = make_world("claude")
    if problem == "not-installed":
        world.host_install_error = HcAcquisitionError("unable to download pinned hc archive")
    else:
        world.host_exit_code = 1
    world.begin_restart()
    world.end_restart(seconds=30)
    seen = world.measure(f"host {problem}")
    failure = seen["agentList"][0]["startupFailure"]
    assert text in failure["message"], seen
    assert "`mobe agent start claude --name writer --member editor`" in failure["message"], seen
    assert seen["stored"] == "running" and not seen["running"], seen
    assert seen["hostStarts"] == (0 if problem == "not-installed" else 1), seen


def test_two_messages_start_it_once(not_restored) -> None:
    world = not_restored("claude")
    _host_later(world, "still-absent")
    answers = [world.send("first"), world.send("second")]
    world.wait(world.running)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("two messages")
    assert all(answer["ok"] for answer in answers), seen
    assert seen["running"] and seen["starts"] == 1, seen
    assert "startupFailure" not in seen["agentList"][0], seen


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
@pytest.mark.parametrize("state", HOST_LATER)
def test_a_new_message_starts_it(not_restored, state, harness) -> None:
    world = not_restored(harness)
    _host_later(world, state)
    answer = world.send("hello")
    world.wait(world.running)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure(f"new message, host {state}", answer=answer)
    assert answer["ok"], seen
    assert seen["running"] and seen["starts"] == 1, seen
    assert world.session in world.starts()[0], seen


@pytest.mark.parametrize("arrives", ["after-the-round", "during-the-round"])
def test_mail_for_the_agent_starts_its_named_entry_member(make_world, arrives) -> None:
    """The mail goes to the Agent's own address; the entry of its cell reads it, and here that is ``editor``."""
    world = make_world("claude")
    assert world.agent.uri != world.address
    world.host_can_start = False
    world.begin_restart()
    assert world.wait(lambda: world.host_starts == 1), world.measure("the wait has not begun")
    if arrives == "during-the-round":
        world.send("hello", to=world.agent.uri)
        world.host_can_start = True
        world.end_restart()
    else:
        world.end_restart()
        seen = world.measure("the round is over")
        assert seen["starts"] == 0 and seen["stored"] == "running", seen
        world.host_can_start = True
        world.send("hello", to=world.agent.uri)
    world.wait(world.running)
    seen = world.measure(f"mail for the Agent, {arrives}")
    assert seen["running"] and seen["starts"] == 1, seen


def _given_up_before_the_entry_is_known(make_world) -> World:
    """A message for the Agent waits, the round is over, and nobody knows which member reads it."""
    world = make_world("claude")
    world.entry_is_known = False
    world.host_can_start = False
    world.begin_restart()
    assert world.wait(lambda: world.host_starts == 1), world.measure("the wait has not begun")
    world.send("hello", to=world.agent.uri)
    world.end_restart()
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("the round is over, the entry is not known")
    assert seen["starts"] == 0 and seen["stored"] == "running" and seen["hostStarts"] == 1, seen
    return world


def _looking_for_the_entry() -> int:
    return sum(thread.name == "mobe-restore-entry" for thread in threading.enumerate())


def _the_entry_becomes_known(world: World) -> None:
    world.host_can_start = True
    world.entry_is_known = True


def test_mail_that_waits_for_the_entry_to_be_known_starts_it(make_world) -> None:
    """The restore gave up while nobody knew which member reads the mail; no other message comes afterwards."""
    world = _given_up_before_the_entry_is_known(make_world)
    _the_entry_becomes_known(world)
    world.wait(world.running)
    seen = world.measure("the entry is known")
    assert seen["running"] and seen["starts"] == 1, seen


def test_the_wait_for_the_entry_ends_and_the_next_message_starts_it(make_world, monkeypatch) -> None:
    monkeypatch.setattr(members, "_ENTRY_WAIT_SECONDS", 1.0, raising=False)
    world = _given_up_before_the_entry_is_known(make_world)
    ended = world.wait(lambda: _looking_for_the_entry() == 0)
    assert ended, world.measure("still looking for the entry")
    _the_entry_becomes_known(world)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("the entry is known after the wait")
    assert seen["starts"] == 0 and not seen["running"], seen
    world.send("again", to=world.agent.uri)
    world.wait(world.running)
    seen = world.measure("the next message")
    assert seen["running"] and seen["starts"] == 1, seen


def test_only_one_wait_for_the_entry_runs_for_a_member(make_world) -> None:
    world = _given_up_before_the_entry_is_known(make_world)
    assert _looking_for_the_entry() == 1, world.measure("the wait has not begun")
    for _ in range(3):
        members.retry_for_waiting_message(world.app, world.row)
    looking = _looking_for_the_entry()
    assert looking == 1, world.measure("asked again", looking=looking)
    _the_entry_becomes_known(world)
    world.wait(world.running)
    seen = world.measure("the entry is known")
    assert seen["running"] and seen["starts"] == 1, seen


@pytest.mark.parametrize("end", ["time-is-up", "an-error"])
def test_a_wait_for_the_entry_that_ended_can_begin_again(make_world, monkeypatch, end) -> None:
    """However the wait ended, it leaves nothing behind that keeps a later one from starting the Agent."""
    if end == "time-is-up":
        monkeypatch.setattr(members, "_ENTRY_WAIT_SECONDS", 1.0, raising=False)
    world = _given_up_before_the_entry_is_known(make_world)
    find = world.app._harness_entry_member

    def fails_for_the_wait(agent):
        if threading.current_thread().name == "mobe-restore-entry":
            raise RuntimeError("the entry cannot be read")
        return find(agent)

    if end == "an-error":
        world.app._harness_entry_member = fails_for_the_wait
    ended = world.wait(lambda: _looking_for_the_entry() == 0)
    assert ended, world.measure("still looking for the entry")
    world.app._harness_entry_member = find
    monkeypatch.setattr(members, "_ENTRY_WAIT_SECONDS", 60.0, raising=False)
    members.retry_for_waiting_message(world.app, world.row)
    looking = _looking_for_the_entry()
    assert looking == 1, world.measure("asked again", looking=looking)
    _the_entry_becomes_known(world)
    world.wait(world.running)
    seen = world.measure("the entry is known")
    assert seen["running"] and seen["starts"] == 1, seen


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
@pytest.mark.parametrize("before", ["nothing", "a-refused-start-by-hand"])
def test_a_message_some_time_after_the_round_starts_it(not_restored, before, harness) -> None:
    """The runtime has forgotten the named member by then; its address must still take the message."""
    world = not_restored(harness)
    if before != "nothing":
        world.start_host()
        world.host.silent = True
        assert not world.start_by_hand()["ok"]
        world.host.silent = False
    time.sleep(ONE_TRY_SECONDS)
    world.measure(f"some time after the round, before: {before}")
    _host_later(world, "answers-again")
    answer = world.send("hello")
    world.wait(world.running)
    seen = world.measure("message some time later", answer=answer)
    assert seen["running"] and seen["starts"] == 1, seen


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
def test_a_start_by_hand_starts_it(not_restored, harness) -> None:
    world = not_restored(harness)
    _host_later(world, "still-absent")
    answer = world.start_by_hand()
    world.wait(world.running)
    seen = world.measure("start by hand, host still-absent", answer=answer)
    assert answer["ok"], seen
    assert seen["running"] and seen["starts"] == 1, seen
    assert world.session in world.starts()[0], seen


class _RemovedMeanwhile(dict):
    """The refused restores; a retry removes them right after a reader took them."""

    def items(self):
        taken = tuple(super().items())
        self.clear()
        return taken


def test_the_list_answers_while_a_retry_removes_the_reason(not_restored) -> None:
    world = not_restored("claude")
    world.app._not_restored = _RemovedMeanwhile(world.app._not_restored)
    seen = world.measure("reason removed while the list is read")
    assert len(seen["agentList"]) == 1, seen
    assert not world.app._not_restored, seen


@pytest.mark.parametrize("back", ["by-message", "by-hand"])
def test_later_messages_do_not_ask_the_host_once_it_runs(not_restored, back) -> None:
    world = not_restored("claude")
    _host_later(world, "still-absent")
    answer = world.send("hello") if back == "by-message" else world.start_by_hand()
    assert world.wait(world.running), world.measure("not back", answer=answer)
    time.sleep(SETTLE_SECONDS)
    supervisor = world.app._member_terminal_supervisor
    read = supervisor.member_roles_snapshot
    questions: list[int] = []

    def member_roles_snapshot(keys):
        questions.append(len(keys))
        return read(keys)

    supervisor.member_roles_snapshot = member_roles_snapshot
    world.send("second")
    world.send("third")
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("messages to an Agent that runs again", questions=questions)
    assert 0 not in questions and seen["starts"] == 1, seen


def test_a_launch_changed_during_the_retry_is_not_started_by_it(not_restored) -> None:
    world = not_restored("claude")
    _host_later(world, "still-absent")
    before = launch_resource_token(world.app.desired_state.load(), world.row)
    world.host_is_installed.clear()
    world.send("hello")
    supervisor = world.app._member_terminal_supervisor
    assert world.wait(lambda: not supervisor._acquire_future.done()), world.measure("no retry")
    world.app.desired_state.upsert_harness(replace(world.row, session_ref=str(uuid4())))
    after = launch_resource_token(world.app.desired_state.load(), world.row)
    assert after and after != before
    world.host_is_installed.set()
    assert world.wait(lambda: world.host_starts == 2), world.measure("the host was not started")
    time.sleep(2 * SETTLE_SECONDS)
    seen = world.measure("launch changed during the retry")
    assert seen["starts"] == 0 and not seen["running"], seen


def test_a_registration_answered_too_late_does_not_block_the_agent(not_restored) -> None:
    world = not_restored("claude")
    _host_later(world, "still-absent")
    register = world.app._harnesses.register_restore
    late: list[object] = []

    def register_restore(settlement_id, specs):
        accepted = register(settlement_id, specs)
        if not late:
            late.append(accepted)
            raise TimeoutError("the answer came too late")
        return accepted

    world.app._harnesses.register_restore = register_restore
    world.send("first")
    if not world.wait(world.running):
        world.send("second")
        world.wait(world.running)
    seen = world.measure("registration accepted, answer too late", late=late)
    assert late and late[0], seen
    assert seen["running"] and seen["starts"] == 1, seen


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
def test_a_start_by_hand_gives_the_reason_while_the_host_is_silent(not_restored, harness) -> None:
    """The program may still run in a host that does not answer, so nothing is started."""
    world = not_restored(harness)
    world.start_host()
    world.host.silent = True
    refused = world.start_by_hand()
    seen = world.measure("start by hand, host silent", answer=refused)
    assert not refused["ok"] and refused["code"] == "TERMINAL_HOST_UNAVAILABLE", seen
    assert "did not answer" in refused["error"], seen
    assert seen["starts"] == 0 and seen["stored"] == "running", seen
    world.host.silent = False
    answer = world.start_by_hand()
    world.wait(world.running)
    seen = world.measure("start by hand, host answers again", answer=answer)
    assert answer["ok"] and seen["running"] and seen["starts"] == 1, seen
    assert world.session in world.starts()[0], seen


def test_a_start_by_hand_while_it_runs_is_still_refused(not_restored) -> None:
    world = not_restored("claude")
    _host_later(world, "still-absent")
    assert world.start_by_hand()["ok"]
    assert world.wait(world.running), world.measure("not back")
    refused = world.start_by_hand()
    seen = world.measure("second start by hand", answer=refused)
    assert not refused["ok"] and refused["code"] == "AGENT_ALREADY_RUNNING", seen
    assert seen["running"] and seen["starts"] == 1, seen


def test_a_start_by_hand_during_a_message_retry_starts_it_once(not_restored) -> None:
    world = not_restored("claude")
    _host_later(world, "still-absent")
    world.host_is_installed.clear()
    world.send("hello")
    supervisor = world.app._member_terminal_supervisor
    assert world.wait(lambda: not supervisor._acquire_future.done()), world.measure("no retry")
    release = Timer(SETTLE_SECONDS, world.host_is_installed.set)
    release.start()
    answer = world.start_by_hand()
    release.join()
    world.wait(world.running)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("message and start by hand together", answer=answer)
    assert answer["ok"], seen
    assert seen["running"] and seen["starts"] == 1 and seen["hostStarts"] == 2, seen
