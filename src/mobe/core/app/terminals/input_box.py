# Decision record (#2827, 2026-12-25):
# - The screen answers one question only: is the input box certainly empty, with the cursor in it? Everything unclear is
#   "no", and then nothing is typed.
# - Empty means: the cursor stands on the first place, right behind the prompt mark if there is one, and from there to
#   the end of the row there is nothing but a hint. A hint is faint; its first letter is inverse if a cursor is drawn.
# - The box is one row between two rules (Claude and Pi; recorded 2026-12-25). Both hide the real cursor and draw one
#   inverse cell, Pi in the first column. While Pi works, its upper rule has a word in it, so its box counts as not empty.
#   agy is not recorded. Without rules (Codex) the hint has to be there, because Codex shows it only while nothing is
#   written, not even an empty line.
# - A program that hides the real cursor draws one inverse cell; more than one is unclear. That counts only between two
#   rules, because the selected row of a menu can look the same. Without rules the real cursor has to be shown, on a hint
#   that is faint from its first letter. Codex 0.164.0 and 0.178.0 do it so (recorded 2026-12-25).
# - Unknown means "not empty" here too. A style code that is not surely a colour ends "faint", so the text after it is
#   text. Its "inverse" stays for counting drawn cursors, but such a cell is not the first letter of a hint. A sequence
#   that is not listed (cursor moves A B D d, erasing J K P, save and restore, unknown ones) means: no known cursor.
# - Listed is what hc 0.1.22 paints (formatter.zig 412-526, 753-885, 1682, 2021; vt.rs 710-744). A new style starts
#   with a plain "0" there, and each attribute has its own sequence. X only comes with a step over the same cells. The
#   scroll region (r, s) comes after the text and before the last cursor position, so it moves nothing that counts.
# - Drafts that still look empty: only blanks behind the cursor; in Pi only a prompt mark and a space, which is the empty
#   box of agy; and in Pi an empty line before a line that begins with eight rule characters.
"""Whether the input box of an Agent program is empty, read from the paint that hc sends to a new viewer."""

import re
import unicodedata

_TOKEN = re.compile(
    r"\x1b\[([0-?]*)[ -/]*([@-~])|\x1b[\]P_^X].*?(?:\x07|\x1b\\)|\x1b[ -/]*.|.", re.DOTALL)
_STILL = re.compile(
    r"\x18|\x0e|\x1bH|\x1b\].*|\x1b[()*+][AB0]|\x1b[no~|]"
    r"|\x1b\[(?:3g|\d+;\d+[rs]|=\d+;1u|1\"q|\?(?!1048|(?:3|6|47|69|1047)h)\d+[hl])", re.DOTALL)
_COLOUR = re.compile(r"[34]8;(?:5;\d+|2;\d+;\d+;\d+)")
_BEFORE = re.compile(r"(?:[❯›>]\s)?")
_FAINT, _INVERSE = "2", "7"


def input_box_is_empty(paint):
    rows, cursor, shown = _screen(paint.decode("utf-8", "replace"))
    if cursor is None:
        return False
    line, column = cursor
    row = rows.get(line, {})
    before = "".join(row.get(place, " ")[0] for place in range(column))
    behind = [style for place, (char, style) in sorted(row.items()) if place >= column and char.strip()]
    if _BEFORE.fullmatch(before) is None or any(_FAINT not in style for style in behind[1:]):
        return False
    if behind and _FAINT not in behind[0] and (behind[0] != _INVERSE or len(behind) == 1):
        return False
    ruled = all("".join(rows.get(near, {}).get(place, " ")[0] for place in range(8)) == "─" * 8
                for near in (line - 1, line + 1))
    return ruled or bool(shown and behind and _FAINT in behind[0])


def _screen(paint):
    """The cells as (character, style) by row and column, the place of the cursor or None, and if it is the real one."""
    rows, line, column, style, shown = {}, 0, 0, "", None
    for match in _TOKEN.finditer(paint):
        token, arguments, command = match.group(), match.group(1), match.group(2)
        if command == "m":
            if arguments in ("", "0"):
                style = ""
            elif arguments in (_FAINT, _INVERSE):
                style += arguments
            elif _COLOUR.fullmatch(arguments) is None:
                style = style.replace(_FAINT, "") + "?"
        elif token == "\x1b[!p":
            shown, style = True, ""
        elif token in ("\x1b[?25h", "\x1b[?25l"):
            shown = token == "\x1b[?25h"
        elif token in ("\x1b[2J", "\x1b[?1049h"):
            rows.clear()
        elif command == "H" and re.fullmatch(r"\d*;?\d*", arguments):
            line, column = (int(number or 1) - 1 for number in f"{arguments};".split(";")[:2])
        elif command in ("G", "C", "X") and (arguments or "1").isdigit():
            count = int(arguments or 1)
            if command == "X":
                rows[line] = {place: cell for place, cell in rows.get(line, {}).items()
                              if not column <= place < column + count}
            else:
                column = count - 1 if command == "G" else column + count
        elif token == "\r":
            column = 0
        elif token == "\n":
            line += 1
        elif len(token) == 1 and (kind := unicodedata.category(token)) != "Cc":
            if kind not in ("Mn", "Me", "Cf"):
                rows.setdefault(line, {})[column] = (token, style)
                column += 2 if unicodedata.east_asian_width(token) in "WF" else 1
        elif _STILL.fullmatch(token) is None:
            return {}, None, False
    if shown is False:
        drawn = [(at, place) for at, row in rows.items() for place, cell in row.items() if _INVERSE in cell[1]]
        return rows, drawn[0] if len(drawn) == 1 else None, False
    return rows, (line, column) if shown else None, shown
