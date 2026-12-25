"""Human rendering for the org membership commands."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from mobe.cli.output import confirm, notice, progress, warn


INVITATION_DISCLOSURE = '加入时将向组织提供账号和设备证明。'
INVITATION_NOT_SUBMITTED = '未提交加入申请。'
INVITATION_PENDING_IN_FLIGHT = '之前提交的加入申请仍在处理。'
EARLIER_REQUEST_WAIT = '这台设备之前的加入申请仍在处理，约一分钟后会自动用新链接继续。'
WAITING_FOR_OWNER = '正在等组织所有者确认'
FIRST_ATTEMPT_UNCERTAIN = (
    '加入可能仍在后台进行；请先用 mobe org list 查看，若尚未加入，用同一条邀请再运行一次。'
)
THIS_INVITATION_NOT_SUBMITTED = '这条邀请的加入申请尚未提交；稍后用同一条邀请再运行一次。'
PENDING_LIMIT_STOPPED = (
    '组织所有者暂未确认，已停止等待。加入请求仍存在；请先用 mobe org list 查看，'
    '若尚未加入，稍后用同一条邀请再运行一次即可继续，不会重复提交。'
)
PENDING_LIMIT_NOT_SUBMITTED = '组织所有者暂未确认，已停止等待。' + THIS_INVITATION_NOT_SUBMITTED
PENDING_INTERRUPTED = (
    '已停止等待。加入请求仍存在；请先用 mobe org list 查看，'
    '若尚未加入，稍后用同一条邀请再运行一次即可继续，不会重复提交。'
)
PENDING_INTERRUPTED_UNCERTAIN = '已停止等待。' + FIRST_ATTEMPT_UNCERTAIN
PENDING_INTERRUPTED_NOT_SUBMITTED = '已停止等待。' + THIS_INVITATION_NOT_SUBMITTED
PENDING_TRANSPORT_TIMEOUT = (
    '等待回复超时，已停止等待。加入请求仍存在或已生效；请先用 mobe org list 查看，'
    '若尚未加入，稍后用同一条邀请再运行一次即可继续，不会重复提交。'
)
PENDING_TRANSPORT_TIMEOUT_UNCERTAIN = '等待回复超时，已停止等待。' + FIRST_ATTEMPT_UNCERTAIN
PENDING_TRANSPORT_TIMEOUT_NOT_SUBMITTED = '等待回复超时，已停止等待。' + THIS_INVITATION_NOT_SUBMITTED
PENDING_DISCONNECTED = (
    '与本地服务连接断开，已停止等待。加入请求仍存在或已生效；请先用 mobe org list 查看，'
    '若尚未加入，稍后用同一条邀请再运行一次即可继续，不会重复提交。'
)
PENDING_DISCONNECTED_UNCERTAIN = '与本地服务连接断开，已停止等待。' + FIRST_ATTEMPT_UNCERTAIN
PENDING_DISCONNECTED_NOT_SUBMITTED = '与本地服务连接断开，已停止等待。' + THIS_INVITATION_NOT_SUBMITTED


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


def verified_join_progress(
    *, json_output: bool, limit_seconds: float
) -> Callable[[float], None]:
    return partial(
        _announce_verified_join, json_output=json_output, limit_seconds=limit_seconds
    )


def request_progress(*, json_output: bool) -> Callable[[float], None]:
    return partial(_announce_request, json_output=json_output)


def announce_earlier_request(seconds: float, *, json_output: bool) -> None:
    """Say on stderr that an earlier join request is still being answered and how long this waits."""
    progress(
        "org-join",
        EARLIER_REQUEST_WAIT,
        json_output=json_output,
        detail=EARLIER_REQUEST_WAIT,
        waitSeconds=round(seconds),
    )


def announce_waiting_for_owner(*, json_output: bool) -> None:
    """Say on stderr that the command is still waiting for the organization owner's confirmation."""
    progress("org-join", WAITING_FOR_OWNER, json_output=json_output, detail=WAITING_FOR_OWNER)


def announce_pending_interrupted(
    *, json_output: bool, pending_seen: bool, attempt_sent: bool = True
) -> None:
    """Say on stderr after Ctrl+C how to check and resume without claiming an unseen request exists."""
    if pending_seen:
        message = PENDING_INTERRUPTED
    elif attempt_sent:
        message = PENDING_INTERRUPTED_UNCERTAIN
    else:
        message = PENDING_INTERRUPTED_NOT_SUBMITTED
    progress("org-join", message, json_output=json_output, detail=message)


def _announce_join(seconds: float, *, json_output: bool) -> None:
    message = (
        "Joining: redeeming invite / fetching roster, then announcing device and bootstrapping "
        f"OrgFS (up to {seconds:g}s)."
    )
    progress("org-join", message, json_output=json_output, detail=message)


def _announce_verified_join(
    _seconds: float, *, json_output: bool, limit_seconds: float
) -> None:
    message = f"正在加入组织，最多约 {limit_seconds:g} 秒；可能要等组织所有者的设备确认。"
    progress("org-join", message, json_output=json_output, detail=message)


def _announce_request(seconds: float, *, json_output: bool) -> None:
    message = (
        "Checking the membership mailbox. An approved reply starts the join on this device "
        f"(up to {seconds:g}s)."
    )
    progress("org-request", message, json_output=json_output, detail=message)
