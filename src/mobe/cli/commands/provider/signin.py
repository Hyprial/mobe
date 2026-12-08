# Decision record (C1 A, provider-magpie line, 2026-12-08):
# - The daemon drives and waits.  The CLI begins the sign-in once with
#   ``user.provider.login`` (``kind: subscription``) and then parks in
#   ``user.provider.login.status`` with ``waitSeconds`` (t1rd ruling 2026-12-08).
#   The daemon answers that wait at a terminal state, when the verification URL
#   or user code differs from the start of the wait, or when the wait runs out.
# - At most two parked waits, in order and without a loop: one for the
#   verification URL when the flow began without it (``installing``), one for
#   the end.  A flow still open after its waits is SUBMIT_OUTCOME_UNKNOWN naming
#   the operation; it is not cancelled, because the daemon owns the flow.
# - Each request has its own function, so the daemon-request architecture gate
#   sees one call site per function and none inside a loop.
# - The IPC request outlives the daemon's wait: its timeout is
#   ``WAIT_SECONDS + 15``, the deadline the IPC server keeps for a parked read.
# - No browser is opened: the CLI shows the link and the code once and waits.
#   Under ``--json`` they go to stderr as one progress record so stdout keeps
#   exactly one result object.
# - Ctrl-C after the daemon answered with an operation asks
#   ``user.provider.login.cancel`` exactly once, then the interrupt propagates.
# - ``failed`` and ``canceled`` are MODEL_AUTH_UNAVAILABLE naming the state.
# - The flow result carries no callback prompt, so this command offers no way to
#   paste a callback URL (``user.provider.login.callback`` stays unused here).
"""Subscription sign-in for ``mobe provider login --subscription``."""

from __future__ import annotations

from typing import Any

from mobe.cli.output import CliResult, notice, progress
from mobe.error import codes

WAIT_SECONDS = 900
CANCEL_SECONDS = 15.0
_TERMINAL = ("done", "failed", "canceled")


def run_subscription_login(services: Any, provider: str, *, json_output: bool) -> CliResult:
    """Begin the daemon's sign-in, park for its end and map it to the result."""

    flow = _begin(services, provider)
    operation_id = flow["operationId"]
    try:
        if flow["state"] not in _TERMINAL and not flow.get("verificationUrl"):
            flow = _wait(services, operation_id)
        if flow.get("verificationUrl"):
            _show(flow, provider, json_output=json_output)
            if flow["state"] not in _TERMINAL:
                flow = _wait(services, operation_id)
    except KeyboardInterrupt:
        _cancel(services, operation_id)
        raise
    state = flow["state"]
    details = {"provider": provider, "operationId": operation_id, "state": state}
    if state == "done":
        return CliResult({"ok": True, **details}, render=lambda data: f"{data['provider']} signed in")
    if state in _TERMINAL:
        raise services.CliError(
            codes.MODEL_AUTH_UNAVAILABLE, f"The {provider} sign-in ended {state}.", details
        )
    raise services.CliError(
        codes.SUBMIT_OUTCOME_UNKNOWN,
        f"The {provider} sign-in was still {state} when the wait ended; "
        "the daemon keeps it open, so check `mobe provider list` before signing in again.",
        {**details, "nextSteps": ["mobe provider list"]},
    )


def _begin(services: Any, provider: str) -> dict[str, Any]:
    return services.runtime.request(
        "user.provider.login", {"provider": provider, "kind": "subscription"}
    )


def _wait(services: Any, operation_id: str) -> dict[str, Any]:
    return services.runtime.request(
        "user.provider.login.status",
        {"operationId": operation_id, "waitSeconds": WAIT_SECONDS},
        timeout=WAIT_SECONDS + 15.0,
    )


def _cancel(services: Any, operation_id: str) -> None:
    services.runtime.request(
        "user.provider.login.cancel",
        {"operationId": operation_id},
        timeout=CANCEL_SECONDS,
    )


def _show(flow: dict[str, Any], provider: str, *, json_output: bool) -> None:
    url = flow["verificationUrl"]
    code = flow.get("userCode")
    if json_output:
        progress("verification", "", json_output=True, provider=provider, verificationUrl=url, userCode=code)
        return
    lines = [f"Sign in to {provider}: open this URL", f"  {url}"]
    if code:
        lines.append(f"  code: {code}")
    lines.append("  (waiting for the sign-in to finish; Ctrl-C cancels it)")
    notice("\n".join(lines))
