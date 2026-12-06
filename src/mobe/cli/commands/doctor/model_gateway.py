"""Present the daemon's model directory and binding inspection."""

from mobe.cli.commands.common.support import JsonObject


def model_gateway_check(report: object) -> JsonObject:
    unknown = {"name": "model-gateway", "status": "unknown", "detail": "Model diagnostics unavailable."}
    if not isinstance(report, dict) or report.get("gateway") not in ("available", "unavailable"):
        return unknown
    members = report.get("members")
    if not isinstance(members, list):
        return unknown
    reasons = [row.get("reason") for row in members if isinstance(row, dict)]
    if len(reasons) != len(members) or any(reason not in (
        "available", "unbound", "gateway-unavailable", "model-not-found"
    ) for reason in reasons):
        return unknown
    missing = reasons.count("model-not-found")
    unbound = reasons.count("unbound")
    if missing or "gateway-unavailable" in reasons:
        status = "fail"
    elif unbound or report["gateway"] == "unavailable":
        status = "warn"
    else:
        status = "ok"
    return {"name": "model-gateway", "status": status, "metrics": report,
            "detail": (f"Gateway {report['gateway']}. Members with an available model: {reasons.count('available')}, "
                       f"missing model: {missing}, gateway unavailable: {reasons.count('gateway-unavailable')}, "
                       f"unbound: {unbound}.")}
