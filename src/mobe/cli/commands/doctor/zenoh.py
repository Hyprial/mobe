"""The ``mobe doctor`` Zenoh session check.

Split from ``commands.py`` to keep that module under the structural line
gate; the check owns the closed/degraded fail and the rebuild age window.

Decision (KP-285, t1rd 2026-12-07): the four rows that were built without an
action carry one, written here because this module produces the row. The
session's own events are all logged under ``zenoh.session`` (opened, closed,
rebuilt, reopened, replay_failed), so that is what the log actions read. The
endpoints come from the daemon's environment or from ``mobe init --listen
--connect``, which the no-endpoint fail already named. A peer that never
connected is read, not restarted: its dial failure reason is in the row's own
metrics, and the cause (this node's network, or that peer being down) cannot
be told apart from here.

Decision (KP-285 review, t1rd 2026-12-08): the log actions use only the log
command's own options and name the events to look for in the description. A
pipe after ``mobe log`` is not used: the command prints one block per entry
as soon as one entry of the result is wider than the terminal table, and a
text filter after it then keeps a single field line without the timestamp.
The session events are logged at info level, and the log command has no
filter on the event, so the level is the narrowest option it offers here.

Decision (KP-289, t1rd 2026-12-08): the closed/degraded fail already had an
action whose command named the default home's daemon log file by a fixed
path. Doctor is run against other homes, where that command reads another
installation's log or no file. The command is now the same ``_SESSION_LOG``
the two rebuild actions use, because ``mobe log`` reads the state directory
doctor was pointed at and works without a daemon. Only the command and the
description changed; the status, the detail and the metrics are the ones
this module produced before.

Decision (t1rd 2026-12-08): the three log actions select the session events
by name (``--event zenoh.session``) and no longer by level. ``mobe log`` now
has the event filter the KP-285 review lacked, so the reason for narrowing
by level is gone. The command keeps ``--component daemon``, because the
worker log has entries under the same event stem. The descriptions still
name the entry to look for: the filter returns every session event, and only
the row knows which one carries the cause.
"""

from __future__ import annotations

import time

from mobe.cli.commands.common.support import JsonObject


#: A degraded session retries with a 30 s capped backoff and a healthy
#: forwarding redial took 0.7-9.2 s on hq.  Warn only after a rebuild has
#: outlived both by a wide margin, so a normal redial never flaps doctor while
#: a stuck rebuild still surfaces.
_ZENOH_REBUILD_WARN_AFTER_MS = 60_000

_SESSION_LOG = "mobe log --component daemon --event zenoh.session"


def _metrics(result: JsonObject, base: dict[str, object]) -> dict[str, object]:
    metrics = dict(base)
    zenoh = result.get("zenoh")
    transport = zenoh.get("transport") if isinstance(zenoh, dict) else None
    if isinstance(transport, dict):
        metrics["transport"] = dict(transport)
    forwarding = result.get("forwarding")
    if not isinstance(forwarding, dict):
        metrics["connectionTelemetry"] = {
            "state": "unavailable",
            "reason": "forwarding-absent",
        }
    else:
        telemetry = forwarding.get("connectionTelemetry")
        metrics["connectionTelemetry"] = (
            telemetry
            if isinstance(telemetry, dict)
            else {"state": "unavailable", "reason": "capability-absent"}
        )
        for key in ("derpMapURL", "derpMapSource"):
            if isinstance(forwarding.get(key), str):
                metrics[key] = forwarding[key]
    return metrics


def _never_connected_check(
    result: JsonObject, base: dict[str, object]
) -> JsonObject | None:
    metrics = _metrics(result, base)
    telemetry = metrics.get("connectionTelemetry")
    slots = telemetry.get("slots") if isinstance(telemetry, dict) else None
    never_connected = [
        slot.get("peer")
        for slot in slots or ()
        if isinstance(slot, dict)
        and isinstance(slot.get("dialFailures"), int)
        and slot["dialFailures"] > 0
        and slot.get("splicesEstablished") == 0
    ]
    if not never_connected:
        return None
    first = never_connected[0]
    return {
        "name": "zenoh",
        "status": "warn",
        "detail": (
            f"{len(never_connected)} forwarding peer(s) failed dialing and "
            "never established a splice"
        ),
        "action": {
            "command": "mobe doctor --json",
            "description": (
                f"The forwarding peer {first} was dialed and never connected. "
                "Rerun doctor with --json and read this row's "
                "connectionTelemetry slots: dialFailureReasons counts why "
                "each dial failed (refused means nothing listens at that "
                "endpoint, so check the peer daemon and the connect endpoint "
                "it is given; a timeout means this node cannot reach it, so "
                "check the network between them; lastDialError carries the "
                "latest error when one was recorded). Doctor cannot tell a "
                "down peer from a local network fault."
            ),
        },
        "metrics": metrics,
    }


def _zenoh_doctor_check(result: JsonObject) -> JsonObject:
    """Check the running daemon's explicit Zenoh transport endpoints.

    Discovery is disabled by design, so a daemon with neither a listen nor a
    connect endpoint is deterministically isolated from every other node.
    That is a hard failure (not a warning): the node cannot send or receive
    across the mesh no matter what.
    """

    zenoh = result.get("zenoh")
    if not isinstance(zenoh, dict):
        return {
            "name": "zenoh",
            "status": "warn",
            "detail": "daemon did not report Zenoh endpoints; upgrade the daemon",
            "action": {
                "command": "mobe daemon upgrade status",
                "description": (
                    "This daemon does not report its Zenoh endpoints, so this "
                    "check cannot run against it; that is the behavior of a "
                    "daemon older than this CLI. Read the upgrade state with "
                    "this command. When it reports a newer version installed, "
                    "restart the daemon onto it with `mobe daemon upgrade "
                    "apply`; otherwise wait for the upgrade timer to install "
                    "one. Then rerun doctor."
                ),
            },
        }
    session = zenoh.get("session")
    if isinstance(session, dict):
        state = session.get("state")
        if state in {"closed", "degraded"}:
            detail = (
                "the Zenoh session is "
                f"{state}; declarations and publishes cannot "
                "reach the mesh until it reopens"
            )
            attempts = session.get("recoveryAttempts")
            if isinstance(attempts, int) and attempts > 0:
                detail += f" ({attempts} reopen attempts"
                last = session.get("recoveryLastError")
                detail += f", last error: {last})" if last else ")"
            return {
                "name": "zenoh",
                "status": "fail",
                "detail": detail,
                "metrics": _metrics(result, session),
                "action": {
                    "command": _SESSION_LOG,
                    "description": (
                        "This command prints every daemon zenoh.session "
                        "entry; look for the zenoh.session.closed entry "
                        "and read its reason. Deploy the session-reacquire "
                        "fix or restart the daemon."
                    ),
                },
            }
        connection_check = _never_connected_check(result, session)
        if connection_check is not None:
            return connection_check
        if state == "rebuilding":
            since = session.get("rebuildingSinceMs")
            if not isinstance(since, int) or isinstance(since, bool):
                return {
                    "name": "zenoh",
                    "status": "warn",
                    "detail": (
                        "the Zenoh session reports a rebuild without a start "
                        "time; re-run doctor, or inspect the rebuild log"
                    ),
                    "action": {
                        "command": _SESSION_LOG,
                        "description": (
                            "The daemon reports a Zenoh session rebuild but "
                            "no start time for it, so its age cannot be "
                            "judged. This command prints every daemon "
                            "zenoh.session entry; look for the "
                            "zenoh.session.rebuilt and "
                            "zenoh.session.reopened entries, then rerun "
                            "doctor; if the row stays, restart the daemon so "
                            "the session is opened afresh."
                        ),
                    },
                    "metrics": _metrics(result, session),
                }
            age_ms = max(0, int(time.time() * 1000) - since)
            seconds = age_ms / 1000
            if age_ms < _ZENOH_REBUILD_WARN_AFTER_MS:
                return {
                    "name": "zenoh",
                    "status": "ok",
                    "detail": (
                        f"rebuild in flight for {seconds:.1f}s; declarations "
                        "and publishes resume on the new session"
                    ),
                    "metrics": _metrics(result, session),
                }
            return {
                "name": "zenoh",
                "status": "warn",
                "detail": (
                    f"the Zenoh session has been rebuilding for {seconds:.1f}s "
                    f"(threshold {_ZENOH_REBUILD_WARN_AFTER_MS / 1000:.0f}s); "
                    "the rebuild may be stuck"
                ),
                "metrics": _metrics(result, session),
                "action": {
                    "command": _SESSION_LOG,
                    "description": (
                        f"The Zenoh session has been rebuilding for "
                        f"{seconds:.0f}s, well past a normal redial. This "
                        "command prints every daemon zenoh.session entry; "
                        "look for the zenoh.session.rebuilt, "
                        "zenoh.session.reopened and "
                        "zenoh.session.replay_failed entries and read the "
                        "last one. Restart the daemon with `mobe daemon "
                        "restart` if the session has not returned to open by "
                        "the time you look."
                    ),
                },
            }
    listen = zenoh.get("listen")
    connect = zenoh.get("connect")
    if not isinstance(listen, list) or not isinstance(connect, list):
        listen = connect = ()
    if not listen and not connect:
        return {
            "name": "zenoh",
            "status": "fail",
            "detail": (
                "no explicit Zenoh listen/connect endpoints are configured and "
                "auto-discovery is disabled; this node cannot reach any other "
                "node (configuration check: no endpoints means no peers by "
                "construction)"
            ),
            "action": {
                "command": (
                    "mobe init --listen tcp/<this-host>:<port> "
                    "--connect tcp/<peer-host>:<port>"
                ),
                "description": "Configure explicit Zenoh endpoints, then restart the daemon.",
            },
        }
    connection_check = _never_connected_check(
        result, session if isinstance(session, dict) else {}
    )
    if connection_check is not None:
        return connection_check
    return {
        "name": "zenoh",
        "status": "ok",
        "detail": (
            "explicit Zenoh endpoints are configured; configured is not "
            "reachable -- actual peer connectivity must be proven by a real "
            "send/ack"
        ),
        "metrics": _metrics(result, {"listen": list(listen), "connect": list(connect)}),
    }
