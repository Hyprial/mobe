"""Present the daemon's model directory and binding inspection.

Decision (KP-285, t1rd 2026-12-07): every row that is not ``ok`` carries an
action that names the concrete next step, written here because this module
produces the row. A saved model that the gateway no longer lists is a fail:
the saved selection must be re-saved with an ID the gateway lists. A member
with no saved selection is a warn: one must be saved. A report that cannot be
read is unknown and is re-asked; nothing in it points at a binding to change.
The action names the first affected agent and member, because the report
carries them, and every command it names exists in the CLI.
"""

from mobe.cli.commands.common.support import JsonObject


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
    missing = reasons.count("model-not-found")
    unbound = reasons.count("unbound")
    status, action = _verdict(report, members, missing, unbound)
    return {"name": "model-catalog", "status": status, "metrics": report,
            "detail": (f"Catalog {report['catalog']}. Members with an available model: {reasons.count('available')}, "
                       f"missing model: {missing}, catalog unavailable: {reasons.count('catalog-unavailable')}, "
                       f"unbound: {unbound}."),
            **({"action": action} if action is not None else {})}


def _first(members: list, reason: str) -> dict | None:
    return next((row for row in members if row.get("reason") == reason), None)


def _status_command(row: dict) -> str:
    return f"mobe agent model status {row.get('agentId')} --member {row.get('member')} --json"


def _verdict(report, members, missing, unbound) -> tuple[str, JsonObject | None]:
    stale = _first(members, "model-not-found")
    if stale is not None:
        return "fail", {
            "command": _status_command(stale),
            "description": (
                f"The saved model for {stale.get('agentId')}/{stale.get('member')} is "
                "not in the model gateway's directory. Read the saved selection "
                "with this command, then re-save it with `mobe agent model "
                "configure` using a model ID the gateway lists and the "
                "binding and Cell revisions this command reports."
            ),
        }
    unreachable = _first(members, "catalog-unavailable")
    if unreachable is not None or report["catalog"] == "unavailable":
        return "fail", {
            "command": "mobe user provider list",
            "description": (
                "The model gateway did not answer, so saved model selections "
                "cannot be checked. List the providers the gateway knows; if "
                "one is missing, add it with `mobe user provider login`, then "
                "rerun doctor."
            ),
        }
    unconfigured = _first(members, "unbound")
    if unconfigured is not None:
        return "warn", {
            "command": _status_command(unconfigured),
            "description": (
                f"{unconfigured.get('agentId')}/{unconfigured.get('member')} has "
                "no saved model selection. Read its binding and Cell revisions "
                "with this command, then save a selection with `mobe agent "
                "model configure`, giving an exact model ID and a saved "
                "connection reference."
            ),
        }
    return "ok", None
