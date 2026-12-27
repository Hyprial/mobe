"""Present the daemon's model directory and binding inspection.

Decision (KP-285, t1rd 2026-12-07): every row that is not ``ok`` carries an
action that names the concrete next step, written here because this module
produces the row. A saved model that the gateway no longer lists is a fail:
the saved selection must be re-saved with an ID the gateway lists. A member
with no saved selection is a warn: one must be saved. A report that cannot be
read is unknown and is re-asked; nothing in it points at a binding to change.
The action names the first affected agent and member, because the report
carries them, and every command it names exists in the CLI.

Decision (KP-285 review, 2026-12-08): the status rules are the ones this
module had before actions were added and are not changed by them. A gateway
that does not answer is a fail only when a bound member could not be checked
(``catalog-unavailable``); with no bound member it stays a warn, because
nothing saved is known to be wrong. The action is chosen after the status.
While the gateway does not answer, the action names the gateway whatever the
status: a model selection cannot be saved against a gateway that lists
nothing. Only with the gateway answering does a warn name the unbound member.
The gateway is the magpie service, named by its own CLI; the vendor word the
term lint reserves for wire keys does not appear here.

Decision (KP-225, owner 2026-12-25): where the system has no user service
manager (Windows), the magpie service commands do not exist, so the action
tells the user to open magpie instead.

Decision (#2994, 2026-12-25): the daemon's report names the first problem to
fix, and the row starts with the sentence every CLI refusal uses for it. A
daemon that names no problem gives the row it gave before.
"""

from mobe.cli.commands.common.support import JsonObject
from mobe.error import codes
from mobe.kernel import user_service_manager


def model_catalog_check(report: object) -> JsonObject:
    unknown = {
        "name": "model-catalog",
        "status": "unknown",
        "detail": "Model diagnostics unavailable.",
        "action": {
            "command": "mobe doctor --json",
            "description": (
                "The daemon did not return a readable model report. Rerun "
                "doctor; if the row stays unknown, read the "
                "doctor.model-catalog error with `mobe log`."
            ),
        },
    }
    if not isinstance(report, dict) or report.get("catalog") not in ("available", "unavailable"):
        return unknown
    members = report.get("members")
    if not isinstance(members, list):
        return unknown
    reasons = [row.get("reason") for row in members if isinstance(row, dict)]
    if len(reasons) != len(members) or any(reason not in (
        "available", "unbound", "catalog-unavailable", "model-not-found"
    ) for reason in reasons):
        return unknown
    problem = report.get("problem")
    sentence = codes.MAGPIE_PROBLEMS.get(problem) if isinstance(problem, str) else None
    missing = reasons.count("model-not-found")
    unbound = reasons.count("unbound")
    if missing or "catalog-unavailable" in reasons:
        status = "fail"
    elif unbound or sentence or report["catalog"] == "unavailable":
        status = "warn"
    else:
        status = "ok"
    if problem in ("not-installed", "no-models"):
        action = {"command": "mobe doctor", "description": f"{sentence} Then rerun doctor."}
    else:
        action = _action(report, members, status)
    return {"name": "model-catalog", "status": status, "metrics": report,
            "detail": (f"{sentence + ' ' if sentence else ''}Catalog {report['catalog']}. Members with an available model: {reasons.count('available')}, "
                       f"missing model: {missing}, catalog unavailable: {reasons.count('catalog-unavailable')}, "
                       f"unbound: {unbound}."),
            **({"action": action} if action is not None else {})}


def _first(members: list, reason: str) -> dict | None:
    return next((row for row in members if row.get("reason") == reason), None)


def _status_command(row: dict) -> str:
    return f"mobe agent model status {row.get('agentId')} --member {row.get('member')} --json"


_GATEWAY_DOWN = {
    "command": "magpie daemon status",
    "description": (
        "The model gateway (the magpie service) did not answer, so saved "
        "model selections cannot be checked. Read its state with this "
        "command: if it says the service is not installed, run "
        "`magpie daemon install --no-web`; if it says it is not running, run "
        "`magpie daemon start`. Then rerun doctor."
    ),
}

_GATEWAY_CLOSED = {
    "command": "magpie serve",
    "description": (
        "The model gateway (magpie) could not be read, so saved model "
        "selections cannot be checked. mobe cannot start it on this system. "
        "If it is not open, open the Magpie app, or run this command in a "
        "terminal and keep it open, then rerun doctor. To open the app at "
        "every sign-in, run `magpie autostart on`. If it is already open, "
        "close it and open it again."
    ),
}


def _gateway_action() -> JsonObject:
    return dict(_GATEWAY_CLOSED if user_service_manager() is None else _GATEWAY_DOWN)


def _unbound_action(row: dict) -> JsonObject:
    return {
        "command": _status_command(row),
        "description": (
            f"{row.get('agentId')}/{row.get('member')} has no saved model "
            "selection. Read its binding and Cell revisions with this "
            "command, then save a selection with `mobe agent model "
            "configure`, giving an exact model ID and a saved connection "
            "reference."
        ),
    }


def _action(report, members, status: str) -> JsonObject | None:
    if status == "fail":
        stale = _first(members, "model-not-found")
        if stale is not None:
            return {
                "command": _status_command(stale),
                "description": (
                    f"The saved model for {stale.get('agentId')}/{stale.get('member')} is "
                    "not in the model gateway's directory. Read the saved selection "
                    "with this command, then re-save it with `mobe agent model "
                    "configure` using a model ID the gateway lists and the "
                    "binding and Cell revisions this command reports."
                ),
            }
        return _gateway_action()
    if report["catalog"] == "unavailable":
        return _gateway_action()
    unconfigured = _first(members, "unbound")
    if unconfigured is not None:
        return _unbound_action(unconfigured)
    return None
