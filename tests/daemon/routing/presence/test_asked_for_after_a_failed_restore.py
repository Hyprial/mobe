"""What a user asks for counts more than the rules of an automatic restore (#2853).

The restore round could not bring the Agent back.  Then the user starts it by hand
or sends it a message, while something else is true as well: the Agent was idle for
a long time, it is never to be restored by itself, the user names another
conversation, stops or deletes it meanwhile, or the round still holds it.

``restart_world`` says which parts are real.  Every case prints ``MEASURED`` lines
before it checks anything (use ``-rA`` to see them in a pass).
"""

from __future__ import annotations

import time
from threading import Event, Thread
from uuid import uuid4

import pytest

from mobe.core.app.application import restore
from mobe.core.app.terminals import HcAcquisitionError, members
from mobe.core.runtime.harness.runtime import launcher
from mobe.kernel import DaemonRequestError

from .restart_world import SETTLE_SECONDS, World

SHORT_ROUND_SECONDS = 12.0
HOLD_SECONDS = 30.0
FAILS_AFTER_SECONDS = 0.3
LONG_START_SECONDS = 4.0
SHORT_ANSWER_SECONDS = 1.0


@pytest.fixture
def make_world(tmp_path_factory, monkeypatch):
    monkeypatch.setattr(restore, "RESTORE_ROUND_SECONDS", SHORT_ROUND_SECONDS)
    built: list[World] = []

    def make(harness: str = "claude", others: tuple[str, ...] = ()) -> World:
        world = World(tmp_path_factory.mktemp("hc"), "editor", harness, others, save_models=True)
        built.append(world)
        world.host_can_start = False
        return world

    yield make
    for world in built:
        world.close()


def _not_restored(world: World) -> World:
    world.restart_daemon()
    seen = world.measure("the round is over, the host never answered")
    assert seen["starts"] == 0 and not seen["running"] and seen["stored"] == "running", seen
    world.host_can_start = True
    return world


def _leave_alone(world: World, rule: str) -> None:
    if rule == "idle":
        world.leave_the_agent_idle()
    else:
        world.app._restore_policy.set_agent("writer", "never")


@pytest.mark.parametrize("rule", ["idle", "never"])
@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
def test_a_start_by_hand_starts_an_agent_that_a_restart_leaves_alone(make_world, harness, rule) -> None:
    world = _not_restored(make_world(harness))
    _leave_alone(world, rule)
    answer = world.start_by_hand()
    world.wait(world.running)
    seen = world.measure(f"start by hand, {rule}", answer=answer)
    assert answer["ok"], seen
    assert seen["running"] and seen["starts"] == 1, seen
    assert world.session in world.starts()[0], seen
    assert "startupFailure" not in seen["agentList"][0], seen


@pytest.mark.parametrize("rule", ["idle", "never"])
def test_a_message_starts_an_agent_that_a_restart_leaves_alone(make_world, rule) -> None:
    world = _not_restored(make_world())
    _leave_alone(world, rule)
    answer = world.send("hello")
    world.wait(world.running)
    seen = world.measure(f"message, {rule}", answer=answer)
    assert answer["ok"] and seen["running"] and seen["starts"] == 1, seen


def test_a_start_by_hand_with_another_conversation_starts_nothing(make_world) -> None:
    world = _not_restored(make_world())
    before = world.host_starts
    refused = world.start_by_hand(sessionRef=str(uuid4()))
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("start by hand with another conversation", answer=refused)
    assert not refused["ok"] and refused["code"] == "AGENT_ALREADY_RUNNING", seen
    assert world.session in refused["error"] and "`mobe agent stop writer`" in refused["error"], seen
    assert seen["starts"] == 0 and not seen["running"] and seen["hostStarts"] == before, seen
    assert seen["stored"] == "running", seen


@pytest.mark.parametrize(("harness", "code"), [("pi", "HARNESS_LAUNCH_UNTRUSTED"), ("claude", "INVALID_ARGUMENT")])
def test_a_start_by_hand_that_refuses_to_approve_the_folder_starts_nothing(make_world, harness, code) -> None:
    """The saved launch of the Pi Agent carries ``--approve``; the answer is that of an ordinary start."""
    world = _not_restored(make_world(harness))
    before, saved = world.host_starts, world.app.desired_state.load().harnesses
    refused = world.start_by_hand(approve=False)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("start by hand that refuses to approve the folder", answer=refused)
    assert not refused["ok"] and refused["code"] == code, seen
    assert seen["starts"] == 0 and not seen["running"] and seen["hostStarts"] == before, seen
    assert world.app.desired_state.load().harnesses == saved, seen
    answer = world.start_by_hand()
    world.wait(world.running)
    seen = world.measure("start by hand without a word about the folder", answer=answer)
    assert answer["ok"] and seen["running"] and seen["starts"] == 1, seen


def test_a_start_by_hand_with_its_own_conversation_starts_it(make_world) -> None:
    world = _not_restored(make_world())
    world.save_the_conversation()
    answer = world.start_by_hand(sessionRef=world.session)
    world.wait(world.running)
    seen = world.measure("start by hand with the saved conversation", answer=answer)
    assert answer["ok"] and seen["running"] and seen["starts"] == 1, seen


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
def test_a_start_by_hand_that_names_a_missing_conversation_starts_nothing(make_world, harness) -> None:
    """The user named it, so it is continued or refused; the Agent stays as it was and can still continue it later."""
    world = _not_restored(make_world(harness))
    world.lose_the_conversation()
    before, saved = world.host_starts, world.app.desired_state.load().harnesses
    refused = world.start_by_hand(sessionRef=world.session)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("start by hand names a missing conversation", answer=refused)
    assert not refused["ok"] and refused["code"] == "RESUME_SESSION_NOT_FOUND", seen
    assert world.session in refused["error"] and "nothing was started" in refused["error"], seen
    assert seen["starts"] == 0 and not seen["running"] and seen["hostStarts"] == before, seen
    assert world.app.desired_state.load().harnesses == saved, seen
    assert seen["agentList"][0].get("restoreStatus") != "new-session", seen
    world.save_the_conversation()
    answer = world.start_by_hand(sessionRef=world.session)
    world.wait(world.running)
    seen = world.measure("the conversation is there again", answer=answer)
    assert answer["ok"] and seen["running"] and seen["starts"] == 1, seen
    assert world.session in world.starts()[0], seen
    assert seen["agentList"][0].get("restoreStatus") != "new-session", seen


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
def test_a_start_by_hand_that_names_no_conversation_opens_a_new_one(make_world, harness) -> None:
    """Claude and Pi get the saved id for the new conversation as well; Codex names it itself."""
    world = _not_restored(make_world(harness))
    world.lose_the_conversation()
    answer = world.start_by_hand()
    world.wait(world.running)
    seen = world.measure("start by hand, the conversation is missing", answer=answer)
    assert answer["ok"] and seen["running"] and seen["starts"] == 1, seen
    assert (world.session in world.starts()[0]) is (harness != "codex"), seen
    assert "--resume" not in world.starts()[0].splitlines(), seen
    assert seen["agentList"][0]["restoreStatus"] == "new-session", seen


def test_a_start_by_hand_says_which_member_has_the_conversation_open(make_world) -> None:
    world = _not_restored(make_world("pi"))
    world.start_host()
    world.run_another_member("reviewer")
    refused = world.start_by_hand()
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("start by hand, another member has the conversation", answer=refused)
    assert seen["agentList"][0]["sessionInUse"] == [{"member": world.member, "usedBy": "reviewer"}], seen
    assert not refused["ok"] and refused["code"] == "HARNESS_START_FAILED", seen
    assert "in use by member reviewer" in refused["error"], seen
    assert seen["starts"] == 0 and not seen["running"], seen


@pytest.mark.parametrize("end", ["stopped", "deleted"])
def test_an_agent_the_user_ends_while_a_start_by_hand_waits_is_not_started(make_world, end) -> None:
    world = _not_restored(make_world())
    world.host_is_installed.clear()
    answers: list[dict] = []
    start = Thread(target=lambda: answers.append(world.start_by_hand()))
    start.start()
    try:
        supervisor = world.app._member_terminal_supervisor
        assert world.wait(lambda: not supervisor._acquire_future.done()), world.measure("no start under way")
        if end == "stopped":
            world.app.handle("agent.stop", {"name": "writer"})
        else:
            preview = world.app.handle("agent.destroy.preview", {"name": "writer"})
            world.app.handle("agent.destroy", {"operationId": preview["operationId"]})
    finally:
        world.host_is_installed.set()
        start.join()
    time.sleep(SETTLE_SECONDS)
    print("MEASURED", {"end": end, "answers": answers, "starts": len(world.starts()), "stored": world.stored()})
    assert not answers[0]["ok"] and "was stopped or deleted" in answers[0]["error"], answers
    assert not world.starts() and not world.running() and world.stored() != "running", answers


def test_a_start_by_hand_resumes_an_agent_whose_program_had_ended(make_world) -> None:
    """The host shows only after the round that the program ended by itself; that is no stop by the user."""
    world = make_world()
    world.start_host()
    world.run_program_before_the_restart()
    world.save_the_conversation()
    world.host.finish_terminal(world.terminal)
    world.host.silent = True
    _not_restored(world)
    world.host.silent = False
    answer = world.start_by_hand()
    world.wait(world.running)
    seen = world.measure("start by hand, the program had ended", answer=answer)
    assert answer["ok"] and seen["running"] and seen["starts"] == 1, seen
    assert world.session in world.starts()[0], seen


@pytest.mark.parametrize("ending", ["fails", "takes-long"])
def test_a_start_by_hand_tells_a_failure_it_can_see(make_world, ending) -> None:
    """The start is accepted at once; what the program does shows a moment later, or much later.

    The reason is one that mobe words itself; every other error reads as an unavailable terminal host, as in an
    ordinary start.
    """
    world = _not_restored(make_world())
    supervisor = world.app._member_terminal_supervisor
    run = supervisor.ensure_running_and_run_terminal

    def run_terminal(*args, **options):
        time.sleep(FAILS_AFTER_SECONDS if ending == "fails" else LONG_START_SECONDS)
        if ending == "fails":
            raise DaemonRequestError("HARNESS_START_FAILED", "the program cannot be executed")
        return run(*args, **options)

    supervisor.ensure_running_and_run_terminal = run_terminal
    answer = world.start_by_hand()
    seen = world.measure(f"start by hand that {ending}", answer=answer)
    if ending == "fails":
        assert not answer["ok"] and answer["code"] == "HARNESS_START_FAILED", seen
        assert "the program cannot be executed" in answer["error"], seen
        return
    assert answer["ok"] and answer["running"] is False, seen
    assert "still being started" in answer["warnings"][0], seen
    assert world.wait(world.running), world.measure("the long start did not end")


def test_a_start_by_hand_that_waits_for_a_free_start_thread_says_so(make_world) -> None:
    """One start may be under way at a time here, and the start of another Agent does not return."""
    world = make_world(others=("second",))
    world.add_agent("second")
    _not_restored(world)
    supervisor, runtime = world.app._member_terminal_supervisor, world.app._harnesses.actor
    run = supervisor.ensure_running_and_run_terminal
    busy, release = Event(), Event()

    def run_terminal(*args, **options):
        if options["member"] == "second":
            busy.set()
            release.wait(HOLD_SECONDS)
        return run(*args, **options)

    supervisor.ensure_running_and_run_terminal = run_terminal
    runtime._start_admission_width = 1
    second = Thread(target=lambda: world._answer("agent.start", {
        "name": "second", "harness": "claude", "member": "second"}))
    second.start()
    try:
        assert busy.wait(HOLD_SECONDS), world.measure("the other start is not under way")
        answer = world.start_by_hand()
        seen = world.measure("no start thread is free", answer=answer, threads=list(runtime._start_threads.values()))
    finally:
        release.set()
        second.join(HOLD_SECONDS)
    assert seen["threads"] == ["claude:second"] and seen["starts"] == 0, seen
    assert answer["ok"] and answer["running"] is False, seen
    assert "still being started" in answer["warnings"][0], seen
    assert world.wait(world.running), world.measure("the start did not follow")


@pytest.mark.parametrize("ending", ["runs", "fails"])
def test_a_start_by_hand_that_takes_longer_than_the_answer_says_so(make_world, monkeypatch, ending) -> None:
    """The answer cannot say that nothing was started: the same try starts the Agent later.

    Until then the list says "starting" and not why the restore failed.  A start that fails gives its own reason.
    """
    monkeypatch.setattr(members, "_BY_HAND_SECONDS", SHORT_ANSWER_SECONDS)
    world = _not_restored(make_world())
    world.host_is_installed.clear()
    answer = world.start_by_hand()
    seen = world.measure("the host is still being installed", answer=answer)
    assert answer["ok"] and answer["running"] is False and seen["starts"] == 0, seen
    warning, = answer["warnings"]
    assert "still being started" in warning and "`mobe agent list`" in warning, seen
    listed = seen["agentList"][0]
    assert listed["runState"]["state"] == "starting" and "startupFailure" not in listed, seen
    if ending == "fails":
        world.host_install_error = HcAcquisitionError("unable to download pinned hc archive")
    world.host_is_installed.set()
    if ending == "fails":
        assert world.wait(lambda: not world.app._restoring_on_message), world.measure("the try is not over")
        listed = world.measure("the installation failed")["agentList"][0]
        assert listed["runState"]["state"] != "starting", listed
        assert "is not installed and could not be installed" in listed["startupFailure"]["message"], listed
        return
    world.wait(world.running)
    seen = world.measure("the host is installed")
    assert seen["running"] and seen["starts"] == 1, seen


def test_an_early_answer_also_tells_what_is_not_used(make_world, monkeypatch) -> None:
    monkeypatch.setattr(members, "_BY_HAND_SECONDS", SHORT_ANSWER_SECONDS)
    world = make_world()
    _not_restored(world)
    world.host_is_installed.clear()
    answer = world.start_by_hand(effort="high")
    world.app.stop_event.set()
    print("MEASURED", {"moment": "an early answer", "answer": answer, "starts": len(world.starts())})
    assert answer["ok"] and answer["running"] is False and not world.starts(), answer
    still, not_used = answer["warnings"]
    assert "still being started" in still, answer
    assert "not used: effort" in not_used, answer


def test_a_start_by_hand_that_waits_while_the_daemon_stops_is_refused_with_that_reason(make_world) -> None:
    world = _not_restored(make_world())
    world.host_is_installed.clear()
    answers: list[dict] = []
    start = Thread(target=lambda: answers.append(world.start_by_hand()))
    start.start()
    supervisor = world.app._member_terminal_supervisor
    assert world.wait(lambda: not supervisor._acquire_future.done()), world.measure("no start under way")
    world.app.stop_event.set()
    world.host_is_installed.set()
    start.join(HOLD_SECONDS)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure("the daemon stops while a start by hand waits")
    assert answers and not answers[0]["ok"] and "mobe is stopping" in answers[0]["error"], seen
    assert seen["starts"] == 0 and seen["stored"] == "running", seen


@pytest.mark.parametrize("more", [{}, {"effort": "high"}])
def test_a_start_by_hand_passes_on_what_the_start_warned_about(make_world, monkeypatch, more) -> None:
    monkeypatch.setattr(launcher, "no_proxy_warnings", lambda _environment: ("one setting was not passed",))
    world = _not_restored(make_world())
    world.start_host()
    answer = world.start_by_hand(**more)
    seen = world.measure("a start with a warning", answer=answer)
    assert answer["ok"] and "one setting was not passed" in answer.get("warnings", ()), seen
    assert any("not used: effort" in item for item in answer["warnings"]) == bool(more), seen


@pytest.mark.parametrize("request_", ["message", "by-hand"])
def test_a_daemon_that_stops_while_the_start_waits_for_the_host_starts_nothing(make_world, request_) -> None:
    world = _not_restored(make_world())
    world.start_host()
    start = Thread(target=lambda: world.send("hello") if request_ == "message" else world.start_by_hand())
    with world.stop_while_a_terminal_waits():
        start.start()
    start.join(HOLD_SECONDS)
    seen = world.measure(f"the daemon stops during a start by {request_}", folders=world.prepared_folders())
    assert request_ == "by-hand" or world.answers[-1]["answer"]["ok"], seen
    assert seen["starts"] == 0 and not seen["running"] and not world.prepared_folders(), seen
    assert seen["stored"] == "running", seen
    world.reopen()
    world.restart_daemon(watch=True)
    seen = world.measure("the next daemon")
    assert seen["running"] and seen["starts"] == 1, seen


@pytest.mark.parametrize("request_", ["message", "by-hand"])
def test_what_is_asked_while_the_round_holds_the_agent_is_not_lost(make_world, request_) -> None:
    """The runtime refuses the try as long as the round holds the Agent."""
    world = make_world()
    world.app._start_runtime()
    runtime = world.app._harnesses
    decide, register = runtime.decide_restore, runtime.register_restore
    held, let_go = Event(), Event()
    refused: list[object] = []

    def decide_restore(*args, **options):
        if not held.is_set():
            held.set()
            let_go.wait(HOLD_SECONDS)
        return decide(*args, **options)

    def register_restore(settlement_id, specs):
        accepted = register(settlement_id, specs)
        if held.is_set() and not accepted:
            refused.append(accepted)
            let_go.set()
            time.sleep(SETTLE_SECONDS)
        return accepted

    runtime.decide_restore, runtime.register_restore = decide_restore, register_restore
    world.begin_restart()
    try:
        assert held.wait(HOLD_SECONDS), world.measure("the round decided nothing")
        world.host_can_start = True
        answer = world.send("hello") if request_ == "message" else world.start_by_hand()
        world.wait(let_go.is_set)
    finally:
        let_go.set()
    world.end_restart()
    world.wait(world.running)
    time.sleep(SETTLE_SECONDS)
    seen = world.measure(f"{request_} while the round holds the Agent", answer=answer, refused=len(refused))
    assert answer["ok"] and refused, seen
    assert seen["running"] and seen["starts"] == 1, seen
