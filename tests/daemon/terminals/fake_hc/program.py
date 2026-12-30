"""The input box of an Agent program behind the fake hc, and hc's framed connection that shows it.

The four looks follow recorded screens of Claude, Codex, Pi and agy. Codex shows the real cursor; Claude and Pi hide
it and draw one inverse cell between two rules, Pi in the first column (recorded, see ``notice_paints``). agy is not
recorded, so ``draws_cursor`` has both ways.
The paint has the parts and the order that hc 0.1.22 sends to a new viewer: modes, screen, cursor, title (read in vt.rs
and formatter.zig).

``typed`` keeps every byte that reached the program. A question takes Enter as an answer and ignores a marked paste, as
measured.
"""

from __future__ import annotations

import json
import struct
from typing import Any

_RULE = "─" * 80
_HEADER = struct.Struct("<IBI")
LOOKS = {
    "claude": ("❯ ", 'Try "edit <filepath> to…"', True, ("  ⏵⏵ bypass permissions on (shift+tab to cycle)",)),
    "codex": ("› ", "Ask Codex to do anything", False, ("  model default · ~/work", "  ← for agents · ? for shortcuts")),
    "pi": ("", "", True, ("~/work (main)", "0.0%/200k (auto)")),
    "agy": ("> ", "", True, ("? for shortcuts",)),
}
_QUESTIONS = {
    "claude": ("Bash command", "", "  touch made", "", "Do you want to proceed?", "❯ 1. Yes", "  2. No", "",
               "Esc to cancel"),
    "codex": ("  Would you like to run the following command?", "", "  $ touch made", "", "› 1. Yes, proceed (y)",
              "  2. No (esc)", "", "  enter continue · esc cancel"),
    "pi": (_RULE, "Trust project folder?", "~/work", "", "→ Trust", "  Do not trust", "",
           "↑↓ navigate  enter select  escape/ctrl+c cancel", _RULE),
    "agy": ("Do you trust the contents of this project?", "", "> Yes, I trust this folder", "  No, exit", "",
            "↑/↓ Navigate · enter Confirm"),
}


class FakeProgram:
    def __init__(self, look: str = "claude") -> None:
        self.look = look
        self.draws_cursor = look in ("claude", "pi")
        self.cols = 100
        self.text = ""
        self.cursor = 0
        self.question = False
        self.cursor_elsewhere = False
        self.typed = bytearray()
        self.sent: list[str] = []
        self.answers = 0
        self.recorded: bytes | None = None

    def add(self, text: str) -> None:
        """The user types at the end of the box."""
        self.text += text
        self.cursor = len(self.text)

    def write(self, line: str) -> None:
        """One ``terminal.send``: a marked paste and Enter."""
        self.typed += f"\x1b[200~{line}\x1b[201~\r".encode()
        if self.question:
            self.question = False
            self.answers += 1
            return
        self.sent.append(self.text[:self.cursor] + line + self.text[self.cursor:])
        self.text, self.cursor = "", 0

    def paint(self) -> bytes:
        """The screen, or the bytes in ``recorded`` as a real program had them."""
        if self.recorded is not None:
            return self.recorded
        rows, at = self._screen()
        line, column = at or (0, 0)
        return ("\x18\x1b[!p\x1b[?2004l\x1b[?1049l\x1b[H\x1b[2J" + ("" if at else "\x1b[?25l")
                + "\x1b[?2004h\x1b[3g\x1b[9G\x1bH\x1b[H" + "\r\n".join(rows)
                + f"\x1b[{line + 1};{column + 1}H\x1b[0m\x1b]2;a title\x1b\\\x1b[?9001l").encode()

    def _screen(self) -> tuple[list[str], tuple[int, int] | None]:
        """The rows, and the place of a cursor that is not hidden."""
        mark, hint, ruled, below = LOOKS[self.look]
        rows = [part for line in self.sent for part in self._wrapped(mark, line)] + ["", "• done", ""]
        if self.question:
            return rows + list(_QUESTIONS[self.look]), None
        line, column = self._place(mark)
        box = self._wrapped(mark, self.text)
        drawn = self.draws_cursor and not self.cursor_elsewhere
        if hint and not self.text:
            box = [mark + (f"\x1b[0m\x1b[7m{hint[0]}\x1b[0m\x1b[2m" if drawn else f"\x1b[0m\x1b[2m{hint[0]}")
                   + f"{hint[1:]}\x1b[0m"]
        elif drawn:
            row = box[line].ljust(column + 1)
            box[line] = f"{row[:column]}\x1b[0m\x1b[7m{row[column]}\x1b[0m{row[column + 1:]}"
        at = None if self.draws_cursor else (0, 0) if self.cursor_elsewhere else (len(rows) + ruled + line, column)
        return rows + ([_RULE, *box, _RULE] if ruled else [*box, ""]) + list(below), at

    def _place(self, mark: str) -> tuple[int, int]:
        rows = self._wrapped(mark, self.text[:self.cursor])
        return len(rows) - 1, len(rows[-1])

    def _wrapped(self, mark: str, text: str) -> list[str]:
        width = self.cols - len(mark)
        rows = [line[at:at + width] for line in text.split("\n") for at in range(0, max(len(line), 1), width)]
        return [(mark if index == 0 else " " * len(mark)) + row for index, row in enumerate(rows)]


def serve_frames(server: Any, stream: Any) -> None:
    """One request on channel 0; ``terminal.attach`` opens channel 1 with the paint. Input is refused."""
    channel, kind, size = _HEADER.unpack(_take(server, stream, _HEADER.size))
    assert (channel, kind) == (0, 0), "a look must not type"
    request = json.loads(_take(server, stream, size))
    answer = server.answer_framed(request)
    if answer is None:
        return
    stream.sendall(_frame(0, json.dumps(answer).encode()))
    if request["method"] == "terminal.attach" and "result" in answer:
        paint = server.programs[answer["result"]["terminal"]["address"]].paint()
        stream.sendall(_frame(1, paint[:50]) + _frame(1, paint[50:]))


def _frame(channel: int, payload: bytes) -> bytes:
    return _HEADER.pack(channel, 0, len(payload)) + payload


def _take(server: Any, stream: Any, size: int) -> bytes:
    data = b""
    while len(data) < size and not server.closing:
        try:
            chunk = stream.recv(size - len(data))
        except TimeoutError:
            continue
        if not chunk:
            break
        data += chunk
    if len(data) < size:
        raise OSError("closed")
    return data
