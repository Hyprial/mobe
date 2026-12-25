"""Failed automatic restarts: a log line for each, and the reason in ``agent.list``.

- The runtime reports every failed automatic start.  ``retrying`` ones raise no alarm.
- Only the refusal for a previous program is shown.  Other errors are the words of a
  program and may hold values that do not belong in a list; they stay in the log.
- A reason counts while the runtime's own row still holds it and the member does not run.
  The next successful start clears that error. A member without a row was stopped or
  deleted; its reason is dropped at the next read.
"""

from __future__ import annotations

import time
from typing import Any
from uuid import uuid4

from mobe.core.runtime.harness import HarnessFailureNotice
from mobe.kernel import ipc_errors


def previous_program_text(error: str | None) -> str | None:
    """The refusal for a previous program inside *error*, or None for any other error."""
    begin = "mobe did not start '"
    if error is None or begin not in error or "previous program (" not in error:
        return None
    return error[error.index(begin):]


def note_failed_restart(app: Any, notice: HarnessFailureNotice) -> None:
    if notice.retrying:
        app._log("warn", "daemon", "daemon.harness.restart_failed", harness=notice.harness_id, detail=notice.error)
    if (text := previous_program_text(notice.error)) is not None:
        app.__dict__.setdefault("_refused_restarts", {})[notice.harness_id] = {
            "operationId": f"restart:{uuid4().hex}", "code": ipc_errors.HARNESS_START_FAILED,
            "message": text, "failedAtMs": time.time_ns() // 1_000_000,
        }


def refused_restart(app: Any, agent: Any, snapshot: Any) -> dict[str, object] | None:
    """Why the member shown on the Agent's row was not started again, while that still holds."""
    noted = app.__dict__.get("_refused_restarts")
    if not noted or snapshot is None:
        return None
    held = {str(status.get("id")) for status in snapshot.statuses}
    for gone in noted.keys() - held:
        noted.pop(gone, None)
    member = app._row_member(agent)
    for status in snapshot.statuses:
        key = str(status.get("id"))
        refusal = noted.get(key)
        if (refusal is not None and status.get("name") == agent.actor and key.partition(":")[2] == member
                and not status.get("running")
                and previous_program_text(str(status.get("error"))) == refusal["message"]):
            return refusal
    return None
