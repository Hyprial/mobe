"""Read-only route/zenoh session staleness probe for ``mobe doctor``.

Decision (KP-289, t1rd 2026-12-08): the fail action already told the user to
grep the default home's daemon log file at a fixed path. Doctor is run against
other homes, where that command reads another installation's log or no file.
The command is now ``mobe log --component daemon --level error``, because
``mobe log`` reads the state directory doctor was pointed at and works
without a daemon. It uses only the log command's own options: the failure is
logged at error level, so the level selects it, and the description names the
error code to look for. A text pipe after ``mobe log`` is not used, for the
reason given in the zenoh check's header. Only the command and the
description changed.

Decision (KP-294, t1rd 2026-12-08): the check built ``<home>/state/logs``
on its own while ``mobe log`` reads ``_state_dir()/logs``. ``HARNESS_STATE_DIR``
puts the state directory beside the home (the unit layout, the E2E runner, a
child that named its own ``MOBE_HOME``), and there the check found no file
and reported nothing about a broken session. It now reads the one state
directory the log command reads, through the same resolver. The ``home``
parameter is gone: no caller in the product passed it, and a second way to
name the directory is what let the two drift apart. The healed row's action
takes the fail row's form for the same reason (it was a ``grep`` over the
file this check happened to read).

Decision (KP-295, t1rd 2026-12-08): the check called ``.get`` on whatever
``json.loads`` returned and compared every timestamp it could parse with
the aware cutoff. A line that is valid JSON but not an object raised
AttributeError; an object whose ``ts`` has no time zone raised TypeError.
``_doctor_result`` catches neither, so one such line ended the whole
``mobe doctor`` in a traceback and every other check with it. The target is
that no shape of log line can make doctor fail. A line counts here exactly
when it is an entry ``mobe log`` would show: the predicate and the timestamp
reader are the log command's own (``_is_log_entry``, ``_entry_timestamp``),
not a second copy. What that narrows: an object without ``level`` or
``component`` is no longer counted, where it was before. The daemon's writer
always writes both, so no real entry is lost. The reader's ``tz-aware``
rule also settles the time-zone case without a comparison of its own.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.common.support import JsonObject
from mobe.cli.commands.log.history import _entry_timestamp, _is_log_entry
from mobe.error import codes


def _route_session_doctor_check() -> JsonObject | None:
    """Log-level, read-only check for stale route/zenoh session handles.

    Main criterion: a ``daemon.lifecycle.operation.failed`` with
    ``errorCode=ROUTE_IO_FAILED``, or an ``inbox.fetch_receipt.publish_failed``
    whose detail says ``session closed``, in the window. If no ``kind=create``
    ``operation.settled``/``succeeded`` follows the last failure, new workers
    are still blocked (FAIL); if one does, it healed but recurred (WARN). No
    session close/open comparison: short-lived sessions and balanced rebuilds
    make that false-positive-heavy. No worker is started.
    """

    path = get_services()._state_dir() / "logs" / "daemon.jsonl"
    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - 12_000_000))
            raw = handle.read().decode("utf-8", "replace")
    except OSError:
        return None

    cutoff = datetime.now(timezone.utc) - timedelta(hours=1)
    fails: list[tuple[datetime, str]] = []
    inbox: list[tuple[datetime, str]] = []
    creates: list[datetime] = []
    saw_rows = False
    for line in raw.splitlines():
        try:
            item = json.loads(line)
        except (TypeError, ValueError):
            continue
        when = _entry_timestamp(item) if _is_log_entry(item) else None
        if when is None or when < cutoff:
            continue
        saw_rows = True
        event = str(item.get("event") or "")
        if event.endswith("operation.failed") and item.get("errorCode") == codes.ROUTE_IO_FAILED:
            fails.append((when, str(item.get("ts"))))
        elif event == "inbox.fetch_receipt.publish_failed" and "session closed" in str(
            item.get("detail") or ""
        ).lower():
            # The inbox holds the same session authority: a receipt publish
            # that fails with session closed is the same stale handle.
            inbox.append((when, str(item.get("ts"))))
        elif (
            (event.endswith("operation.settled") or event.endswith("operation.succeeded"))
            and item.get("kind") == "create"
            and item.get("errorCode") is None
            and item.get("level") == "info"
        ):
            creates.append(when)
    if not saw_rows:
        return None
    # One criterion for both the heal comparison and the reported timestamp:
    # the newest failure across the route and inbox sources, not the last
    # element of the concatenated lists (which reported the inbox timestamp
    # whenever an earlier inbox row existed).
    newest = max((*fails, *inbox), default=None, key=lambda item: item[0])
    last = newest[0] if newest is not None else None
    last_ts = newest[1] if newest is not None else None
    healed = last is not None and any(when > last for when in creates)
    metrics = {
        "windowMin": 60,
        "routeIoFailed": len(fails),
        "inboxFetchReceiptFailed": len(inbox),
        "lastFailureTs": last_ts,
        "createSucceededAfterLastFailure": healed,
    }
    if not fails and not inbox:
        return {
            "name": "route-session",
            "status": "ok",
            "detail": "no ROUTE_IO_FAILED or inbox session-closed publish failure in the last hour",
            "metrics": metrics,
        }
    if healed:
        return {
            "name": "route-session",
            "status": "warn",
            "detail": (
                f"{len(fails)} ROUTE_IO_FAILED lifecycle failure(s) and "
                f"{len(inbox)} inbox fetch-receipt failure(s) in the last hour, "
                "but a kind=create operation succeeded afterwards: it "
                "healed once; watch for recurrence"
            ),
            "action": {
                "command": "mobe log --component daemon --level error",
                "description": (
                    "Route sessions failed in the last hour and recovered on "
                    "their own, so new workers were blocked only until the "
                    "next success. This command prints every error-level "
                    "daemon entry; look for the entries whose errorCode is "
                    "ROUTE_IO_FAILED and note the last timestamp. Rerun doctor "
                    "in an hour: if the row is still a warn or has become a "
                    "fail, the failure is recurring and the fail row's action "
                    "applies."
                ),
            },
            "metrics": metrics,
        }
    return {
        "name": "route-session",
        "status": "fail",
        "detail": (
            f"{len(fails)} ROUTE_IO_FAILED lifecycle failure(s) and "
            f"{len(inbox)} inbox fetch-receipt failure(s) in the last hour, "
            "with no kind=create success after the last one: session reuse is "
            "still broken"
        ),
        "metrics": metrics,
        "action": {
            "command": "mobe log --component daemon --level error",
            "description": (
                "This command prints every error-level daemon entry; look for "
                "the entries whose errorCode is ROUTE_IO_FAILED and read the "
                "last one. Deploy the route-session reacquire fix."
            ),
        },
    }
