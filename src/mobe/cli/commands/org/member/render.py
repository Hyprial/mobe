"""Human rendering for the org membership commands."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from mobe.cli.output import confirm, notice, progress, warn


INVITATION_DISCLOSURE = '加入时将向组织提供账号和设备证明。'
INVITATION_NOT_SUBMITTED = '未提交加入申请。'
EARLIER_REQUEST_WAIT = '这台设备之前的加入申请仍在处理，约一分钟后会自动用新链接继续。'


def confirm_invitation(account: str, *, interactive: bool, disclosed: bool) -> bool:
    notice(f'当前账号 {account}')
    if not disclosed:
        notice(INVITATION_DISCLOSURE)
    return not interactive or confirm('加入组织？')


def explain_org_readiness(*, json_output: bool) -> None:
    warn(
        "An organization marked partial is not ready to switch to. "
        "Check 'mobe org list' and wait for active before using 'mobe org use'.",
        json_output=json_output,
    )


def explain_org_discovery(*, waiting: bool, json_output: bool) -> None:
    hint = (
        "An organization marked waiting-for-sync needs an existing member device online. "
        "Bring that device online and check 'mobe org list' again."
        if waiting else
        "If login was interrupted, check 'mobe org list' again after startup. "
        "If an expected organization is still missing, run 'mobe login' with the same account "
        "to retry discovery or ask an owner for an invitation."
    )
    warn(hint, json_output=json_output)


def join_progress(*, json_output: bool) -> Callable[[float], None]:
    return partial(_announce_join, json_output=json_output)


def request_progress(*, json_output: bool) -> Callable[[float], None]:
    return partial(_announce_request, json_output=json_output)


def announce_earlier_request(seconds: float, *, json_output: bool) -> None:
    """Say on stderr that an earlier join request is still being answered and how long this waits."""
    progress("org-join", EARLIER_REQUEST_WAIT, json_output=json_output, waitSeconds=round(seconds))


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
