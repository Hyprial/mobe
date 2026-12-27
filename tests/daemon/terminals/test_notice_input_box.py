"""The line about a message goes only into an input box that is certainly empty, and never answers a question.

``notice_paints`` has one JSON file per recorded screen of a real program: ``paint_b64`` is what hc sent and ``status`` its
state at that moment. The person who recorded it wrote down whether the input box is empty (``expected``) and whether mobe
may type then (``may_type``). A new file needs no code. With ``known_limit`` a wrong answer is accepted, and pytest lists
that file apart. ``SAFE_SIDE`` names the screens whose empty box is judged "not empty", which also means "not certain".
"""

import base64
import json
import time
from pathlib import Path

import pytest

from mobe.core.app.terminals.notices import NOTICE
from mobe.core.runtime.ports import AgentNotReady, AgentTerminalError
from tests.daemon.terminals.fake_hc.program import LOOKS, FakeProgram
from tests.daemon.terminals.test_agent_notices import ADDRESS, KEY, QUIET_SECONDS, desk as desk
from tests.daemon.terminals.supervisor.test_supervisor_lifecycle import _wait_until

looks = pytest.mark.parametrize("look", LOOKS)
draws = pytest.mark.parametrize("draws", [False, True])


@pytest.fixture
def idle(desk):
    item = desk()
    item.row = item.run()
    item.report(item.row, "idle")
    return item


def _nothing_typed(item):
    with pytest.raises(AgentTerminalError):
        item.terminals.notice(KEY, NOTICE)
    assert (item.program.typed, item.program.answers, item.tries()) == (b"", 0, [])


@looks
def test_without_a_state_nothing_is_typed_and_the_question_stays(desk, look):
    """Measured with Codex 0.156.0 and Pi 1.5.0: hc has no state then, and one line was a yes."""
    item = desk()
    item.run()
    item.program.look, item.program.question = look, True
    _nothing_typed(item)
    assert item.program.question


@looks
def test_a_question_gets_nothing_although_hc_says_idle(idle, look):
    idle.program.look, idle.program.question = look, True
    _nothing_typed(idle)


@pytest.mark.parametrize("state", [None, "working", "blocked", "error"])
def test_the_state_hc_has_now_counts_and_not_the_last_one_mobe_heard(idle, state):
    idle.server._terminals[idle.row.ref].status = state and {"state": state}
    _nothing_typed(idle)


@pytest.mark.parametrize(("look", "draws"), [
    (look, draws) for look in LOOKS for draws in (False, True) if (look, draws) != ("codex", True)])
@pytest.mark.parametrize("state", ["idle", "done"])
@pytest.mark.parametrize("cols", [100, 40])
def test_an_empty_box_gets_the_line(desk, look, draws, state, cols):
    """At 40 columns the line of the earlier turn covers more than one row."""
    item = desk()
    row = item.run()
    program = item.program
    program.look, program.draws_cursor, program.cols, program.sent[:] = look, draws, cols, [NOTICE]
    item.report(row, state)
    item.terminals.notice(KEY, NOTICE)
    assert program.sent == [NOTICE, NOTICE]
    assert item.tries() == [{"terminal": row.ref, "text": NOTICE, **({"if": "idle"} if state == "idle" else {})}]


DRAFTS = [
    (look, text, at_start)
    for look in LOOKS for text in ("a draft", "y", ">", "> ", " ", "   ", "中文", "\n\na draft", "one\n\ntwo", "─" * 20)
    for at_start in (False, True)
    if not (at_start and not text.strip()) and (look, text, at_start) != ("pi", "> ", False)
]


@pytest.mark.parametrize(("look", "text", "at_start"), DRAFTS)
@draws
def test_a_draft_of_the_user_gets_nothing(idle, look, draws, text, at_start):
    """Also with the cursor moved back to the first place, where an empty box has it.

    Not here, because they read like an empty box: only spaces behind the cursor, and "> " in Pi, which is the empty box
    of agy. ``input_box.py`` names both as limits.
    """
    program = idle.program
    program.look, program.draws_cursor = look, draws
    program.add(text)
    program.cursor = 0 if at_start else program.cursor
    _nothing_typed(idle)
    assert program.text == text


@looks
@draws
def test_a_box_without_the_cursor_gets_nothing(idle, look, draws):
    idle.program.look, idle.program.draws_cursor, idle.program.cursor_elsewhere = look, draws, True
    _nothing_typed(idle)


@pytest.mark.parametrize("changed", ["working", "blocked"])
def test_a_state_that_changes_after_the_look_is_refused_by_hc(idle, monkeypatch, changed):
    client = type(idle.supervisor.require_client())
    screen = client.terminal_screen

    def look(self, terminal):
        seen = screen(self, terminal)
        idle.server._terminals[idle.row.ref].status = {"state": changed}
        return seen

    monkeypatch.setattr(client, "terminal_screen", look)
    with pytest.raises(AgentTerminalError) as error:
        idle.terminals.notice(KEY, NOTICE)
    assert idle.program.typed == b"" and isinstance(error.value, AgentNotReady) is (changed == "working")


def test_the_line_is_the_agreed_one():
    assert NOTICE == "[mobe] 有新消息。用 harness_read 读，harness_reply 或 harness_ack 处理"


def test_parts_of_a_paint_that_say_nothing_certain_mean_not_empty():
    from mobe.core.app.terminals.input_box import input_box_is_empty

    program = FakeProgram("codex")
    paint = program.paint()
    assert input_box_is_empty(paint)
    assert input_box_is_empty(paint.replace(b"\x1b[H\x1b[2J", b"\x1b[H\x1b[2Jprimary screen\x1b[?1049h\x1b[!p", 1))
    for broken in (b"", paint[:40], paint.replace(b"\x1b[?2004h", b"\x1b[?6h"), paint.replace(b"\x1b[2m", b"")):
        assert not input_box_is_empty(broken)


HINT = b"dit <filepath> to"


def _claude(change=lambda paint: paint):
    from mobe.core.app.terminals.input_box import input_box_is_empty

    paint = FakeProgram("claude").paint()
    changed = change(paint)
    assert HINT in paint
    return input_box_is_empty(changed), changed != paint


@pytest.mark.parametrize("code", ["22", "0;1", "39", "1", "27", "99", "38;5;8;22", "38;5", "?2", "2;22"])
def test_text_after_a_style_that_is_not_surely_known_is_not_a_hint(code):
    assert _claude(lambda paint: paint.replace(HINT, HINT + f"\x1b[{code}m my text".encode())) == (False, True)


@pytest.mark.parametrize("code", ["38;5;8", "48;5;236", "38;2;2;22;0", "48;2;1;2;3"])
def test_a_faint_hint_with_a_colour_is_still_a_hint(code):
    assert _claude(lambda paint: paint.replace(b"\x1b[2m", f"\x1b[2m\x1b[{code}m".encode())) == (True, True)


def test_an_inverse_cell_with_an_unknown_style_still_counts_as_a_second_cursor():
    extra = b"\x1b[0m\x1b[7m\x1b[1mx\x1b[0m"
    assert _claude(lambda paint: paint.replace(b"\x1b[?9001l", extra + b"\x1b[?9001l")) == (False, True)


@pytest.mark.parametrize("sequence", [
    "\x1b[A", "\x1b[2B", "\x1b[3D", "\x1b[4d", "\x1b[K", "\x1b[J", "\x1b[1P", "\x1b[2L", "\x1b[1S", "\x1b[s", "\x1b[u",
    "\x1b7", "\x1b8", "\x1bM", "\x1bc", "\x1b[?6h", "\x1b[?1048l", "\x1b[4h", "\x1b[5z", "\x1b[?1G", "\x08", "\t",
    "\x1b[", "\x1bPq\x1b\\",
])
def test_a_sequence_that_hc_does_not_paint_means_no_known_cursor(sequence):
    before = b"\x1b]2;a title"
    assert _claude(lambda paint: paint.replace(before, sequence.encode() + before)) == (False, True)


@pytest.mark.parametrize("sequence", [
    "\x1b[>4;2m", "\x1b]7;file:///work\x1b\\", "\x1b[1\"q", "\x1b[=1;1u", "\x1b(0", "\x0e", "\x1b[2;30r\x1b[1;1H",
    "\x1b]8;;https://a.example\x1b\\", "\x1b[?2026l", "\x1b[=0;1u", "\x1b[1;1H\x1b[48;5;236m\x1b[9X\x1b[9C",
])
def test_what_hc_paints_besides_the_text_does_not_hide_an_empty_box(sequence):
    before = b"\x1b]2;a title"
    assert _claude(lambda paint: paint.replace(before, sequence.encode() + before)) == (True, True)


@pytest.mark.parametrize("text", ["\N{WOMAN}\u200d\N{PERSONAL COMPUTER}", "e\u0301", "\ue0b0"])
def test_joined_and_private_characters_in_the_conversation_do_no_harm(text):
    assert _claude(lambda paint: paint.replace("• done".encode(), text.encode())) == (True, True)


def test_a_no_break_space_behind_the_mark_takes_one_place():
    assert _claude(lambda paint: paint.replace("❯ ".encode(), "❯\u00a0".encode())) == (True, True)


RULE = "─" * 80


@pytest.mark.parametrize(("shown", "above", "below", "empty"), [
    (False, "Do you want to proceed?", "  2. No", False),
    (False, RULE, "  2. No", False),
    (False, "Do you want to proceed?", RULE, False),
    (True, "Do you want to proceed?", "  2. No", False),
    (False, RULE, RULE, True),
])
def test_an_inverse_letter_before_faint_text_is_a_cursor_only_between_two_rules(shown, above, below, empty):
    """The selected row of a menu can look like that; between two rules it is how a program draws its cursor."""
    from mobe.core.app.terminals.input_box import input_box_is_empty

    row = "❯ \x1b[0m\x1b[7m1\x1b[0m\x1b[2m. Yes\x1b[0m"
    paint = ("\x18\x1b[!p\x1b[H\x1b[2J" + ("" if shown else "\x1b[?25l") + "\r\n".join((above, row, below))
             + "\x1b[2;3H\x1b[0m\x1b[?9001l")
    assert input_box_is_empty(paint.encode()) is empty


PAINTS = Path(__file__).parent / "notice_paints"


def _recording(name):
    screen = json.loads((PAINTS / f"{name}.json").read_text(encoding="utf-8"))
    return {
        "paint": base64.b64decode(screen["paint_b64"], validate=True), "status": screen["status"],
        "empty": {"empty": True, "not-empty": False}[screen["expected"]],
        "may_type": {True: True, False: False}[screen["may_type"]], "known_limit": screen.get("known_limit", False),
    }


def _recordings(safe_side=()):
    screens = []
    for name in sorted(path.stem for path in PAINTS.glob("*.json")):
        screen, apart, reason = _recording(name), "", ""
        if screen["known_limit"]:
            apart, reason = "known-limit-", "known limit, see input_box.py"
        elif name in safe_side:
            assert screen["empty"] and not screen["may_type"], "only a wrong 'not empty' is on the safe side"
            apart, reason = "safe-side-", "Pi writes a word into the upper rule while it works, so the box is not certain"
        marks = [pytest.mark.xfail(reason=reason, raises=AssertionError, strict=False)] if apart else []
        screens.append(pytest.param(screen, id=apart + name, marks=marks))
    return screens


SAFE_SIDE = ("pi-1.11.0-working", "pi-1.11.0-working-take2")
RECORDINGS = _recordings()


def _a_message_arrives(desk, screen):
    """hc has the recorded state and screen. A message takes the whole way: notices, look, ``terminal.send``."""
    item = desk()
    row = item.run()
    item.program.recorded = screen["paint"]
    state = (screen["status"] or {}).get("state")
    item.server.emit_status(row.ref, screen["status"])
    _wait_until(lambda: getattr(item.supervisor.member_records()[KEY].status, "state", None) == state)
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    if state in ("idle", "done"):
        _wait_until(lambda: item.looks() == 1)
    return item


def _nothing_was_typed(item):
    """Also when the terminal is asked directly, without the state that mobe heard last."""
    time.sleep(QUIET_SECONDS)
    looks = item.looks()
    _nothing_typed(item)
    assert item.looks() == looks + 1


@pytest.mark.parametrize("screen", _recordings(SAFE_SIDE))
def test_a_recorded_screen_is_judged_as_the_person_saw_it(screen):
    from mobe.core.app.terminals.input_box import input_box_is_empty

    assert input_box_is_empty(screen["paint"]) is screen["empty"]


@pytest.mark.parametrize("screen", RECORDINGS)
def test_a_message_types_only_where_the_person_says_it_may(desk, screen):
    item = _a_message_arrives(desk, screen)
    if not screen["may_type"]:
        _nothing_was_typed(item)
        return
    _wait_until(lambda: item.program.sent == [NOTICE])
    time.sleep(QUIET_SECONDS)
    assert item.program.typed == f"\x1b[200~{NOTICE}\x1b[201~\r".encode() and len(item.tries()) == 1


@pytest.mark.parametrize("name", [
    "claude-2.1.358-menu", "claude-2.1.358-menu-move", "codex-0.178.0-menu", "codex-0.178.0-menu-move",
    "pi-1.11.0-menu", "pi-1.11.0-menu-move"])
def test_an_open_menu_gets_nothing_although_hc_says_idle(desk, name):
    """hc does not report these menus, so only the look at the screen keeps Enter out of them.

    The one of Pi has a search field with a drawn cursor, but no rules around it.
    """
    screen = _recording(name)
    assert screen["status"]["state"] == "idle" and not screen["may_type"] and not screen["known_limit"]
    _nothing_was_typed(_a_message_arrives(desk, screen))


def test_the_recorded_screens_are_there():
    assert {"codex-0.164.0-empty", "codex-0.178.0-empty", *SAFE_SIDE} <= {screen.id for screen in RECORDINGS}


def test_every_program_that_gets_a_line_has_a_recorded_empty_box():
    from mobe.core.app.terminals.notices import RECORDED_PROGRAMS

    assert "agy" not in RECORDED_PROGRAMS
    for program in RECORDED_PROGRAMS:
        assert list(PAINTS.glob(f"{program}-*-empty.json"))
