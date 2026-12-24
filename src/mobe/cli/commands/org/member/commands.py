"""Organization membership commands for explicit invitation, join, leave and removal."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import sys
import time
from typing import Any
from uuid import UUID

import typer

from mobe.cli.commands.common.ensure.scope import ACCOUNT_REQUIRED
from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.common.support import CliError, JsonObject
from mobe.cli.commands.org.member.render import (
    INVITATION_DISCLOSURE,
    INVITATION_NOT_SUBMITTED,
    announce_earlier_request,
    confirm_invitation,
    explain_org_readiness,
    join_progress,
    request_progress,
)
from mobe.cli.output import CliResult, notice
from mobe.error import codes

sleep = time.sleep
EARLIER_WAIT_MAX_S = 120.0


def _validated_org(value: str) -> str:
    from mobe.cli.commands.org import commands as org_commands

    return org_commands._validated_org(value)


def _read_link_argument(link: str) -> str:
    from mobe.cli.commands.org import commands as org_commands

    return org_commands._read_link_argument(link)


def _is_account_invitation(invitation: str) -> bool:
    from mobe.cli.commands.org import commands as org_commands

    return org_commands._is_account_invitation(invitation)


def _home_is_initialized() -> bool:
    from mobe.cli.commands.org import commands as org_commands

    return org_commands._home_is_initialized()


def _read_address_argument(address: str) -> str:
    from mobe.cli.commands.org import commands as org_commands

    return org_commands._read_address_argument(address)


def _invite_creation_refusal(code: str, data: object, text: str) -> str | None:
    """Say that no link exists and what to do next; None for a code that leaves the outcome open."""

    details = data if isinstance(data, Mapping) else {}
    if code in {codes.IDENTITY_UNBOUND, ACCOUNT_REQUIRED}:
        return "No invitation was created. Sign in with 'mobe login', then run the command again."
    if code == codes.RATE_LIMITED:
        delay = details.get("retryAfterMs")
        minutes = -(-delay // 60_000) if type(delay) is int and delay > 0 else None
        wait = f"about {minutes} minute(s)" if minutes else "a while"
        return f"No invitation was created because a limit was reached. Wait {wait}, then run the command again."
    if code == codes.SERVICE_UNAVAILABLE and details.get("phase") in {"discovery", "token", "mailbox"}:
        advice = (
            "Check the network connection, then run the command again."
            if details.get("reason") in {"timeout", "unreachable"}
            else "Run the command again later. If it keeps failing, run 'mobe doctor'."
        )
        return (
            "No invitation was created because the sign-in service could not complete the request "
            f"({details['phase']}: {details.get('reason')}). {advice}"
        )
    if code == codes.ORG_MAILBOX_LIMIT_REACHED:
        return f"No invitation was created. {text} Then run the command again."
    if code in {codes.SERVICE_UNAVAILABLE, "ORG_ACTION_NOT_AUTHORIZED"}:
        return f"No invitation was created. {text}"
    return None


def org_invite(
    org: str = typer.Argument(..., help='Organization selector to resolve through the daemon.'),
    verify_account: bool = typer.Option(
        False, "--verify-account", help="Kept for existing scripts. Every invitation now verifies the account and device.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Create a recipient-free org invite link and print it (§5.1).

    The link is a secret; ``--json`` passes the daemon fields through.
    """
    del verify_account
    services = get_services()
    def render(result: Mapping[str, Any]) -> str:
        command = result.get("command")
        link = result["link"]
        lines = [link]
        if isinstance(command, str) and command:
            lines.append(f"或在终端执行：{command}")
        lines.append("（私发，勿贴群）")
        lines.append("对方需要 mobe 0.5.7 或更新版本。链接一小时内有效，只能使用一次。")
        return "\n".join(lines)

    def operation() -> CliResult:
        services = get_services()
        try:
            params = {"org": _validated_org(org), "verifyAccount": True}
            result = services.runtime.request("org.invite", params)
        except CliError as error:
            message = _invite_creation_refusal(error.code, error.data, str(error))
            if message is None:
                raise
            raise CliError(error.code, message, error.data) from error
        if not isinstance(result, dict) or not isinstance(result.get("link"), str):
            raise services.CliError(
                "INVALID_RESPONSE", "org.invite must return the invite link"
            )
        return CliResult({"ok": True, **result}, render=render)

    services.runtime.execute(operation, json_output=json_output)

_INVITATION_REFUSALS = {
    'MEMBER_CONFLICT': (
        'The organization refused the join because the current account or device conflicts with a membership record. '
        'Check the original account and contact the organization owner. If you just left, this device currently cannot rejoin.'
    ),
    'MEMBER_REVOKED': 'The organization revoked this membership. Contact the organization owner.',
    'INVITE_INVALID': (
        'The invitation could not be verified. The link may be invalid, or the account or device may conflict with '
        'an existing record. Check your account and contact the organization owner.'
    ),
    'INVITE_EXPIRED': 'The invitation has expired. Ask the organization owner for a new link.',
    'INVITE_WITHDRAWN': 'The invitation was withdrawn. Ask the organization owner for a new link.',
    'INVITE_CONSUMED': 'The invitation has already been used. Ask the organization owner for a new link.',
    codes.INVITE_SUPERSEDED: '已改用新的邀请链接',
    codes.IDENTITY_CONFLICT: 'The account or device does not match the invitation. Check the signed-in account.',
    codes.RATE_LIMITED: 'Too many invitation checks. Wait before trying again.',
}
_NEW_LINK_HINT = ' If you just switched to a new link, run the command again with it.'


def _org_join_via_ipc(
    method: str,
    build_params: Callable[[], tuple[JsonObject, str | None]],
    *,
    json_output: bool,
    announce: Callable[[float], None] | None = None,
    allow_missing_home: bool = False,
) -> None:
    """Shared daemon join path for ``org join`` and one-step ``org request``.

    ``build_params`` also returns the account the user confirmed for a verified
    invitation. Only such a join waits for an earlier request, and it is sent
    again only while that account is still the signed-in one.
    """
    services = get_services()

    def operation() -> JsonObject:
        services = get_services()

        def send() -> JsonObject:
            from mobe.core.app.invites.join import request_join

            return request_join(
                services.runtime,
                method,
                params,
                announce=announce or join_progress(json_output=json_output),
            )

        def attempt() -> JsonObject:
            try:
                return send()
            except CliError as error:
                message = _INVITATION_REFUSALS.get(error.code) if method == 'org.join' else None
                if message is not None and error.code.startswith('INVITE_') and error.code != codes.INVITE_SUPERSEDED:
                    message += _NEW_LINK_HINT
                if message is None:
                    raise
                raise services.CliError(error.code, message, error.data) from error

        params, owner = build_params()
        try:
            result = attempt()
        except CliError as error:
            wait = _earlier_wait(method, error)
            if wait is None or owner is None:
                raise
            announce_earlier_request(wait, json_output=json_output)
            sleep(wait)
            _require_confirmed_owner(owner)
            result = attempt()
        if not isinstance(result, dict):
            raise services.CliError(
                "INVALID_RESPONSE", f"{method} must return an object"
            )
        if result.get("ok", True) is True and result.get("spaceId"):
            explain_org_readiness(json_output=json_output)
        return {"ok": True, **result}

    services.runtime.execute(operation, json_output=json_output, allow_missing_home=allow_missing_home)


def _earlier_wait(method: str, error: CliError) -> float | None:
    """Seconds to wait before ``org.join`` is sent again with the same link, only after an earlier request."""
    if method != "org.join" or error.code != codes.REQUEST_PENDING or not isinstance(error.data, dict):
        return None
    if error.data.get("earlierRequest") is not True:
        return None
    delay = error.data.get("retryAfterMs")
    return min(delay / 1000, EARLIER_WAIT_MAX_S) if type(delay) is int and delay > 0 else None


def _invitation_status() -> JsonObject:
    services = get_services()
    try:
        status = services.runtime.request('onboarding.status', {})
    except (CliError, RuntimeError, OSError):
        notice('请检查登录状态。' + INVITATION_NOT_SUBMITTED)
        raise
    if not isinstance(status, dict) or type(status.get('authenticated')) is not bool:
        raise CliError('INVALID_RESPONSE', '请检查登录状态。' + INVITATION_NOT_SUBMITTED)
    return status


def _ready_owner(status: JsonObject) -> str:
    owner = status.get('owner')
    if not status['authenticated'] or not isinstance(owner, str) or not owner.strip():
        raise CliError(ACCOUNT_REQUIRED, '请先运行 mobe login，再重试。' + INVITATION_NOT_SUBMITTED,
                       {'nextSteps': ['mobe login']})
    if status.get('phase') != 'serving' or status.get('deviceReady') is not True:
        raise CliError(codes.DEVICE_ENSURE_FAILED, '设备尚未就绪，请检查登录和 daemon 状态。' + INVITATION_NOT_SUBMITTED)
    return owner


def _require_confirmed_owner(owner: str) -> None:
    """Refuse to submit when the signed-in account is no longer the confirmed one."""
    current = _invitation_status()
    if current.get('owner') != owner:
        raise CliError(codes.IDENTITY_CONFLICT, '当前账号已变化。' + INVITATION_NOT_SUBMITTED)
    _ready_owner(current)


def _invitation_params(link: str, *, json_output: bool) -> tuple[JsonObject, str | None]:
    """The join parameters and, for a verified invitation, the account the user confirmed."""
    services = get_services()
    invitation = _read_link_argument(link)
    if not _is_account_invitation(invitation):
        services.require_initialized_mobe_home()
        return {'link': invitation}, None

    interactive = not json_output and services._stdin_isatty() and sys.stderr.isatty()
    status = _invitation_status() if _home_is_initialized() else {'authenticated': False}
    needs_login = not status['authenticated']
    if needs_login and interactive:
        from mobe.cli.commands.login.commands import run_login

        notice(INVITATION_DISCLOSURE)
        try:
            run_login()
        except (Exception, KeyboardInterrupt):
            notice('请检查登录状态。' + INVITATION_NOT_SUBMITTED)
            raise
        status = _invitation_status()

    owner = _ready_owner(status)
    username = status.get('username')
    account = username.strip() if isinstance(username, str) else ''
    if not confirm_invitation(account or owner, interactive=interactive, disclosed=needs_login):
        raise CliError('CONFIRMATION_REQUIRED', '已取消。' + INVITATION_NOT_SUBMITTED)
    _require_confirmed_owner(owner)
    return {'link': invitation}, owner


def org_join(
    link: str = typer.Argument(
        ...,
        help=(
            "The invite link — mobe:// deep link, bare token "
            "or 'v3.<payload>' / 'v4.<payload>' — or '-' to read it from stdin (keeps the "
            "secret out of the shell history)."
        ),
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Join an org from any invite-link form (§5.1/§5.2 path 1)."""
    _org_join_via_ipc(
        "org.join",
        lambda: _invitation_params(link, json_output=json_output),
        json_output=json_output,
        allow_missing_home=True,
    )


def _address_target(value: str) -> str:
    """A waiting authority has a UUID and a mailbox before its directory is selectable."""
    if value.startswith("group-"):
        try:
            parsed = UUID(value.removeprefix("group-"))
        except ValueError:
            pass
        else:
            if parsed.version == 4 and value == f"group-{parsed}":
                return value
    return _validated_org(value)


def org_address(
    org: str = typer.Argument(..., help='Organization selector to resolve through the daemon.'),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Show the shareable organization address for one-step join requests."""
    services = get_services()

    def render(result: Mapping[str, Any]) -> str:
        return result["address"]

    def operation() -> CliResult:
        services = get_services()
        result = services.runtime.request(
            "org.address",
            {"org": _address_target(org)},
        )
        if (
            not isinstance(result, dict)
            or not isinstance(result.get("address"), str)
            or not result["address"]
        ):
            raise services.CliError(
                "INVALID_RESPONSE",
                "org.address must return the organization address",
            )
        return CliResult({"ok": True, **result}, render=render)

    services.runtime.execute(operation, json_output=json_output)


def org_request(
    address: str = typer.Argument(
        ...,
        help=(
            "Shareable organization address returned by 'mobe org address', "
            "or '-' to read it from stdin."
        ),
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Request and join an organization in one step using its shareable address."""
    _org_join_via_ipc(
        "org.request",
        lambda: ({"address": _read_address_argument(address)}, None),
        json_output=json_output,
        announce=request_progress(json_output=json_output),
    )


def org_request_policy_set(
    org: str = typer.Argument(..., help='Organization selector to resolve through the daemon.'),
    accept: bool = typer.Option(
        False,
        "--accept",
        help="Accept one-step join requests sent to this organization's address.",
    ),
    closed: bool = typer.Option(
        False,
        "--closed",
        help="Close join requests so only explicit invite links can join.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Open or close one-step join requests for an organization (owner/admin)."""
    services = get_services()

    def operation() -> JsonObject:
        services = get_services()
        if accept == closed:
            raise services.CliError(
                codes.INVALID_ARGUMENT,
                "pass exactly one of --accept or --closed",
            )
        result = services.runtime.request(
            "org.request_policy.set",
            {"org": _validated_org(org), "accept": accept},
        )
        if not isinstance(result, dict):
            raise services.CliError(
                "INVALID_RESPONSE",
                "org.request_policy.set must return an object",
            )
        return {"ok": True, **result}

    services.runtime.execute(operation, json_output=json_output)

def org_leave(
    org: str = typer.Argument(..., help='Organization selector to resolve through the daemon.'),
    yes: bool = typer.Option(False, "--yes", help="Confirm local departure."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Leave an org on this machine and remove its local replicas."""
    services = get_services()

    def operation() -> JsonObject:
        services = get_services()
        from ..removal import ConfirmationPrompt, confirmed_removal

        name = _validated_org(org)
        prompt = ConfirmationPrompt(
            question=f"Leave {name!r} on this machine?",
            unconfirmed=("CONFIRMATION_REQUIRED", "Re-run with --yes to confirm this local departure."),
            describe=lambda _: (
                f"Leave {name!r} on this machine and remove its local directory and ACL replicas. "
                "An administrator can remove the remote membership separately. "
                "After leaving, this device currently cannot rejoin this organization."
            ),
            incomplete=("INVALID_RESPONSE", "The daemon did not confirm completion of the local departure."),
        )
        result = confirmed_removal(services, "org.leave", {"org": name}, yes=yes, prompt=prompt)
        if not isinstance(result, dict):
            raise services.CliError("INVALID_RESPONSE", "org.leave must return an object")
        return {"ok": True, **result}

    services.runtime.execute(operation, json_output=json_output)

def org_remove(
    org: str = typer.Argument(..., help='Organization selector to resolve through the daemon.'),
    user: str = typer.Argument(..., help="Username to remove from the org."),
    device: list[str] | None = typer.Option(None, '--device', help='Only revoke these active device IDs (repeatable); retain user memberships. Requires --yes. Selecting the last active device also retains membership. Without this option, remove the user and all their devices.'),
    yes: bool = typer.Option(False, '--yes', help='Confirm device cutoff.'),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Remove OrgFS membership, then revoke fixed sidecar devices (owner/admin).

    Use --device to keep membership while revoking selected devices.
    """
    services = get_services()

    def operation() -> JsonObject:
        services = get_services()
        from ..removal import confirmed_removal
        params = {'org': _validated_org(org), 'user': user}
        if device is not None:
            if not yes:
                raise services.CliError('CONFIRMATION_REQUIRED', 'Re-run with --yes to confirm device removal.')
            params['deviceIds'] = device
        result = confirmed_removal(
            services,
            'org.remove',
            params,
            yes=yes,
        )
        if not isinstance(result, dict):
            raise services.CliError("INVALID_RESPONSE", "org.remove must return an object")
        return {"ok": True, **result}

    services.runtime.execute(operation, json_output=json_output)
