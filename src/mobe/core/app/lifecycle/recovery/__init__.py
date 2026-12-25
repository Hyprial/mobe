"""What the recovery thread of the lifecycle coordinator makes of an error.

It tells a row that can never be read from a storage error, names an error without quoting the row, and spaces the
tries and the log lines of an error that stays.
"""

from __future__ import annotations

import sqlite3
import time

UNPLANNABLE_ERRORS = (LookupError, TypeError, ValueError, AttributeError, OverflowError, RecursionError)
_UNDECODABLE_REQUEST = "Could not decode to UTF-8 column 'request_json'"
_PASS_SECONDS = 0.2
_MAX_WAIT_SECONDS = 5.0
_REPEAT_LOG_SECONDS = 300.0


def fault_name(error: BaseException) -> str:
    """The type of an error, and SQLite's own name for it; never its text, which can quote a saved row."""

    code = getattr(error, "sqlite_errorname", None) if isinstance(error, sqlite3.Error) else None
    return f"{type(error).__name__} {code}" if isinstance(code, str) else type(error).__name__


def undecodable_request(error: Exception) -> bool:
    """Whether the saved request is not UTF-8.

    SQLite reports it while it fetches the row, with the class of a locked
    database, so only the message tells them apart. It names the column:
    the same error in another column is a database error like any other.
    """

    return (type(error) is sqlite3.OperationalError and bool(error.args)
            and str(error.args[0]).startswith(_UNDECODABLE_REQUEST))


class RecoveryFaults:
    """The run of unexpected errors one recovery thread is in."""

    def __init__(self) -> None:
        self.count = 0
        self._logged: str | None = None
        self._logged_at = 0.0

    def wait_after(self, fault: BaseException | None) -> float:
        """Seconds to the next pass: the usual pause, growing to a limit while errors go on."""

        self.count = 0 if fault is None else self.count + 1
        return min(_PASS_SECONDS * 2 ** min(self.count, 10), _MAX_WAIT_SECONDS)

    def due_in_log(self, detail: str) -> bool:
        """Whether to log this error: it is another one, or the last line about it is old enough."""

        now = time.monotonic()
        if detail == self._logged and now - self._logged_at < _REPEAT_LOG_SECONDS:
            return False
        self._logged, self._logged_at = detail, now
        return True


__all__ = ["UNPLANNABLE_ERRORS", "RecoveryFaults", "fault_name", "undecodable_request"]
