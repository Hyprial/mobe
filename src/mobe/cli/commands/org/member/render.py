"""Human rendering for the org membership commands."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from mobe.cli.output import progress, warn


def explain_org_readiness(*, json_output: bool) -> None:
    warn(
        "An organization marked partial is not ready to switch to. "
        "Check 'mobe org list' and wait for active before using 'mobe org use'.",
        json_output=json_output,
    )


def join_progress(*, json_output: bool) -> Callable[[float], None]:
    return partial(_announce_join, json_output=json_output)


def request_progress(*, json_output: bool) -> Callable[[float], None]:
    return partial(_announce_request, json_output=json_output)


def _announce_join(seconds: float, *, json_output: bool) -> None:
    message = (
        "Joining: redeeming invite / fetching roster, then announcing device and bootstrapping "
        f"OrgFS (up to {seconds:g}s)."
    )
    progress("org-join", message, json_output=json_output, detail=message)


def _announce_request(seconds: float, *, json_output: bool) -> None:
    message = (
        "Checking the membership mailbox. An approved reply starts the join on this device "
        f"(up to {seconds:g}s)."
    )
    progress("org-request", message, json_output=json_output, detail=message)
