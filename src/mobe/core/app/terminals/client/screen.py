"""One look at a live terminal: hc's record of it, and its screen with styles and the cursor.

``terminal.read`` of hc 0.1.22 has only the text. The cursor and the styles come only with ``terminal.attach``, on a
framed connection: its first bytes repaint the screen and end with the win32 key mode (``paint_state`` in viewers.rs).
With ``observe`` hc takes no input and no size from this viewer. A screen beyond hc's first window of 256 KiB would need
an answer from us; it runs into the time limit and counts as an error.
"""

from __future__ import annotations

import re
import struct
import time
from typing import Any

from .protocol import HcTransportError, TerminalRecord, parse_terminal
from .rpc import _decode_line, _encode_frame, _read_line, _response_error

_HEADER = struct.Struct("<IBI")
_PAINT = re.compile(rb".*?\x1b\[\?9001[hl]", re.DOTALL)


def read_screen(stream: Any, terminal: str, timeout: float) -> tuple[TerminalRecord, bytes]:
    deadline, buffer = time.monotonic() + timeout, bytearray()

    def take(size: int) -> bytes:
        while len(buffer) < size:
            stream.settimeout(max(deadline - time.monotonic(), 0.001))
            chunk = stream.recv(64 * 1024)
            if not chunk or time.monotonic() > deadline:
                raise HcTransportError("hc did not show the screen in time")
            buffer.extend(chunk)
        taken = bytes(buffer[:size])
        del buffer[:size]
        return taken

    try:
        stream.sendall(_encode_frame(1, "hello", {"generation": 1, "framed": True}))
        _result(_read_line(stream, timeout, buffer, whole_answer=True))
        request = _encode_frame(2, "terminal.attach", {"terminal": terminal, "observe": True, "cols": 0, "rows": 0})
        stream.sendall(_HEADER.pack(0, 0, len(request)) + request)
        record, paint = None, b""
        while (whole := _PAINT.match(paint)) is None:
            channel, kind, size = _HEADER.unpack(take(_HEADER.size))
            payload = take(size)
            if channel == 0:
                record = parse_terminal(_result(payload)["terminal"])
            elif kind == 0:
                paint += payload
            else:
                raise HcTransportError("hc ended the view of the terminal")
        if record is None:
            raise HcTransportError("hc sent a screen without its terminal")
        return record, whole.group()
    except (OSError, LookupError, TypeError, ValueError, AttributeError) as error:
        raise HcTransportError(str(error)) from error


def _result(line: bytes) -> Any:
    answer = _decode_line(line)
    if "error" in answer:
        raise _response_error(answer)
    return answer["result"]
