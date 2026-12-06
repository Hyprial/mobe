"""Manage the local viewer's TTY and follow the daemon's terminal generations."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import os
import sys
import time

from mobe.cli.commands.common.services import get_services
from mobe.error import codes

_POLL_INTERVAL = 0.25
_MAX_PENDING = 20


@contextmanager
def operator_tty(json_output: bool) -> Iterator[int | None]:
    if json_output or not (sys.stdin.isatty() and sys.stdout.isatty()):
        yield None
        return
    stdin = sys.stdin.fileno()
    if hasattr(os, "ttyname"):
        device = os.fstat(stdin).st_rdev
        if device != os.fstat(sys.stdout.fileno()).st_rdev:
            yield None
            return
        fd = os.open(os.ttyname(stdin), os.O_RDWR | getattr(os, "O_NOCTTY", 0))
    else:
        fd = os.dup(stdin)
    try:
        if not os.isatty(fd) or os.fstat(fd).st_rdev != os.fstat(stdin).st_rdev:
            raise get_services().CliError(codes.INVALID_ARGUMENT, "The local terminal changed.")
        yield fd
    finally:
        os.close(fd)


def follow_terminal(query: Callable[[str | None], object], *, interactive: bool) -> str:
    previous = None
    pending = 0
    while True:
        result = query(previous)
        state = result.get("state") if isinstance(result, dict) else None
        if state == "attach":
            ref = result.get("terminal")
            if not isinstance(ref, str) or not ref:
                raise get_services().CliError(codes.INVALID_RESPONSE, "Invalid member terminal reference.")
            if not interactive or ref == previous:
                return state
            previous = ref
            pending = 0
        elif state == "pending":
            pending += 1
            if not interactive or pending >= _MAX_PENDING:
                return state
            time.sleep(_POLL_INTERVAL)
        elif state == "ended":
            return state
        else:
            raise get_services().CliError(codes.INVALID_RESPONSE, "Invalid member terminal response.")
