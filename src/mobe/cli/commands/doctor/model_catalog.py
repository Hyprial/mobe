"""Present the daemon's model directory and binding inspection."""

from mobe.cli.commands.common.support import JsonObject


def model_catalog_check(report: object) -> JsonObject:
    unknown = {"name": "model-catalog", "status": "unknown", "detail": "Model diagnostics unavailable."}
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
    if missing or "catalog-unavailable" in reasons:
        status = "fail"
    elif unbound or report["catalog"] == "unavailable":
        status = "warn"
    else:
        status = "ok"
    return {"name": "model-catalog", "status": status, "metrics": report,
            "detail": (f"Catalog {report['catalog']}. Members with an available model: {reasons.count('available')}, "
                       f"missing model: {missing}, catalog unavailable: {reasons.count('catalog-unavailable')}, "
                       f"unbound: {unbound}.")}
