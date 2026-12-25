"""A start ends the program an earlier daemon left of the same member, or refuses and says what to do.

The old programs are real child processes and their rows are read by the real custody authority. The terminal service is
a stand-in that answers with process ids. Where the system cannot say whether a program has a terminal, as on Windows,
that fact alone is replaced. "Untouched" is asked of the system after the step.
"""

from __future__ import annotations

import sys

import pytest

from mobe.core.app.processes.orphan import previous
from mobe.core.runtime.ports import PreviousProgramRemains
from tests.daemon.processes.recovery.programs import Home, Program, TerminalService, row

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX sessions and pseudo-terminals")


@pytest.fixture
def program():  # type: ignore[no-untyped-def]
    started: list[Program] = []

    def start(kind: str) -> Program:
        started.append(Program(kind))
        started[-1].wait_until_ready()
        return started[-1]

    yield start
    for item in started:
        item.end()


@pytest.fixture
def home(tmp_path, actor_host):  # type: ignore[no-untyped-def]
    homes: list[Home] = []

    def open_home(rows, service=None, **facts):  # type: ignore[no-untyped-def]
        homes.append(Home(tmp_path / str(len(homes)), actor_host, rows, service or TerminalService(), **facts))
        return homes[-1]

    yield open_home
    for item in homes:
        item.custody.close(5.0)


@pytest.fixture
def no_terminal_fact(monkeypatch):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(previous, "has_controlling_terminal", lambda _pid: None)


def _refused(home: Home, old: Program, reason: str) -> str:
    with pytest.raises(PreviousProgramRemains) as refusal:
        home.end_previous()
    assert refusal.value.reason == reason
    assert old.alive() and home.custody.status()
    assert "Your messages are kept." in str(refusal.value) and "start it again" in str(refusal.value).lower()
    return str(refusal.value)


@pytest.mark.parametrize("kind", ["background", "beside"])
def test_a_program_without_a_terminal_is_ended_and_the_service_is_not_asked(home, program, kind):
    old, service = program(kind), TerminalService(answers=False)
    opened = home([row(old)], service)

    assert opened.end_previous() == ()

    assert not old.alive() and not opened.custody.status() and service.asked == 0
    assert opened.logged.count("harness.orphan.previous_ended") == 1
    if kind == "beside":
        assert old.child.poll() is None


def test_a_program_in_a_terminal_of_the_service_is_left_to_it(home, program):
    old = program("terminal")
    opened = home([row(old)], TerminalService((old.pid,)))

    assert opened.end_previous() == ()

    assert old.alive() and opened.custody.status()


def test_a_program_in_a_terminal_the_service_does_not_know_holds_the_start_back(home, program):
    old = program("terminal")
    opened = home([row(old)], TerminalService((1,)))

    text = _refused(opened, old, "other-terminal")

    assert "Close that terminal" in text and str(old.pid) in text
    old.child.kill()
    old.child.wait(10)
    assert opened.end_previous() == ()


def test_a_program_in_a_terminal_holds_the_start_back_until_the_service_answers(home, program):
    old, service = program("terminal"), TerminalService(answers=False)
    opened = home([row(old)], service)

    _refused(opened, old, "no-answer")

    service.answers, service.pids = True, (old.pid,)
    assert opened.end_previous() == () and old.alive()


@pytest.mark.usefixtures("no_terminal_fact")
def test_without_the_terminal_fact_the_answer_of_the_service_decides(home, program):
    old, service = program("background"), TerminalService(answers=False)
    opened = home([row(old)], service)
    _refused(opened, old, "no-answer")

    service.answers, service.pids = True, (old.pid,)
    assert opened.end_previous() == () and old.alive()

    service.pids = ()
    assert opened.end_previous() == () and not old.alive()


@pytest.mark.parametrize("kind", ["background", "terminal"])
def test_a_live_terminal_without_a_pid_ends_nothing(home, program, monkeypatch, kind):
    if kind == "background":
        monkeypatch.setattr(previous, "has_controlling_terminal", lambda _pid: None)
    old = program(kind)
    _refused(home([row(old)], TerminalService((None,))), old, "no-answer")


@pytest.mark.usefixtures("no_terminal_fact")
def test_a_service_that_never_ran_is_started_once_and_only_for_a_row_that_needs_it(home, program):
    old, service = program("background"), TerminalService()
    assert home([], service).end_previous() == () and service.asked == 0

    assert home([row(old)], service).end_previous() == ()

    assert service.asked == 1 and not old.alive()


def test_codex_keeps_both_programs_in_terminals_and_loses_the_one_in_the_background(home, program):
    server, viewer, background = program("terminal"), program("terminal"), program("background")
    rows = [row(item, "codex:worker") for item in (server, viewer, background)]
    opened = home(rows, TerminalService((server.pid, viewer.pid)))

    assert opened.end_previous("codex:worker") == ()

    assert server.alive() and viewer.alive() and not background.alive()


def test_a_program_that_ignores_the_stop_is_forced_and_the_user_is_told(home, program, monkeypatch):
    monkeypatch.setattr(previous, "STOP_SECONDS", 0.5)
    old = program("stubborn")

    [notice] = home([row(old)]).end_previous()

    assert not old.alive()
    assert str(old.pid) in notice and "did not end normally" in notice


def test_nothing_starts_beside_a_program_that_cannot_be_ended(home, program, monkeypatch):
    monkeypatch.setattr(previous, "STOP_SECONDS", 0.2)
    monkeypatch.setattr(previous, "FORCE_SECONDS", 0.2)
    monkeypatch.setattr(previous, "terminate_fenced_process", lambda *_a, **_k: False)
    old = program("background")
    _refused(home([row(old)]), old, "running")


def test_a_process_that_got_the_old_number_is_left_alone(home, program):
    other = program("background")
    scheme, _, _ = other.marker.partition(":")
    opened = home([row(other, marker=f"{scheme}:1")])

    assert opened.end_previous() == ()

    assert other.alive() and not opened.custody.status()


def test_another_program_of_the_member_is_ended_and_another_member_is_not(home, program):
    old, other = program("background"), program("background")
    opened = home([row(old), row(other, "claude:second")])

    assert opened.end_previous("pi:worker") == ()

    assert not old.alive() and other.alive()


@pytest.mark.parametrize("missing", ["marker", "pid"])
def test_a_row_without_an_identity_holds_the_start_back_until_maintenance_drops_it(home, program, missing):
    old = program("background")
    opened = home([row(old, **{missing: None})])
    _refused(opened, old, "unidentified")

    opened.now += 61_000
    opened.custody.collect_once()

    assert opened.end_previous() == () and old.alive()


@pytest.mark.parametrize(("facts", "ended"), [
    ({"wanted": "claude", "restored": False}, False),
    ({"wanted": "claude", "in_use": "old"}, False),
    ({"wanted": "claude", "in_use": "other"}, True),
    ({"wanted": "pi", "in_use": "other"}, True),
    ({"wanted": "claude", "deadline": float("inf")}, False),
    ({"wanted": "claude"}, False),
    ({}, True),
], ids=["restoring", "in-use", "another-in-use", "another-program-in-use", "restore-round-under-way", "meant-to-run", "stopped-by-the-user"])
@pytest.mark.parametrize("kind", ["terminal", "background"])
def test_maintenance_leaves_a_terminal_alone_that_is_or_may_be_taken_back(home, program, kind, facts, ended):
    old, other = program(kind), program("terminal")
    pids = {"old": old.pid, "other": other.pid}
    opened = home([row(old)], **{**facts, **({"in_use": pids[facts["in_use"]]} if "in_use" in facts else {})})

    for _ in range(2):
        opened.custody.collect_once()

    if ended or kind == "background":
        assert old.ends_within(5.0)
        opened.custody.collect_once()
        assert not opened.custody.status()
    else:
        assert not old.ends_within(0.5) and opened.custody.status()
    left = kind == "terminal" and facts == {"wanted": "claude"}
    assert opened.logged.count("harness.orphan.left_for_next_start") == int(left)
    assert other.alive()


def test_maintenance_drops_the_row_of_a_terminal_that_ended_by_itself(home, program):
    old = program("terminal")
    opened = home([row(old)], wanted="claude")
    opened.custody.collect_once()
    assert opened.custody.status()

    old.child.kill()
    old.child.wait(10)
    opened.custody.collect_once()

    assert not opened.custody.status()
