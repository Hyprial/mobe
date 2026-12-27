# Decision record (CLI verified-invitation pending wait, 2026-12-24):
# - The retry loop for verified-invitation REQUEST_PENDING lives in the CLI
#   rather than holding the daemon RPC longer: the GUI page gives one RPC call
#   70 s and already drives this same REQUEST_PENDING + retryAfterMs protocol,
#   so blocking longer inside the daemon would break the page. The daemon
#   persists the pending request and resumes the same requestId across calls.
# - One absolute deadline taken from MEMBERSHIP_BUDGETS["join-cli"].seconds
#   bounds the entire command (extended once by the wait for an earlierRequest,
#   matching the page); every RPC call receives only the remaining budget.
"""Organization membership commands for explicit invitation, join, leave and removal."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import sys
import time
from typing import Any, Protocol
from uuid import UUID

import typer

from mobe.cli.commands.common.ensure.scope import ACCOUNT_REQUIRED
from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.common.support import (
    CliError,
    DaemonDisconnectedError,
    DaemonRestoringError,
    IpcTimeoutError,
    JsonObject,
    ORG_JOIN_CLI_BUDGET_SECONDS,
)
from mobe.cli.commands.org.member.render import (
    INVITATION_DISCLOSURE,
    INVITATION_NOT_SUBMITTED,
    INVITATION_PENDING_IN_FLIGHT,
    PENDING_DISCONNECTED,
    PENDING_DISCONNECTED_NOT_SUBMITTED,
    PENDING_DISCONNECTED_UNCERTAIN,
    PENDING_LIMIT_NOT_SUBMITTED,
    PENDING_LIMIT_STOPPED,
    PENDING_TRANSPORT_TIMEOUT,
    PENDING_TRANSPORT_TIMEOUT_NOT_SUBMITTED,
    PENDING_TRANSPORT_TIMEOUT_UNCERTAIN,
    announce_earlier_request,
    announce_pending_interrupted,
    announce_waiting_for_owner,
    confirm_invitation,
    explain_org_readiness,
    join_progress,
    request_progress,
    verified_join_progress,
)
from mobe.cli.output import CliResult, notice
from mobe.error import codes

sleep = time.sleep
monotonic = time.monotonic
PENDING_NOTICE_INTERVAL_S = 20.0
EARLIER_REQUEST_FLOOR_S = 30.0
STATUS_CHECK_TIMEOUT_S = 15.0
RESTORE_POLL_INTERVAL_S = 0.25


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
_NOT_INVITED_REFUSAL = (
    'Timed out waiting for the organization owner to confirm membership. '
    'Try again here with the same invitation first. '
    'If it says the invitation has already been used, ask the owner for a new one '
    'and join from a new data directory: '
    'MOBE_HOME=/path/to/new-home mobe login && MOBE_HOME=/path/to/new-home mobe org join -'
)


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
    invitation. Verified ``org.join`` repeats on ``REQUEST_PENDING`` within one
    ``MEMBERSHIP_BUDGETS["join-cli"]`` deadline (extended once for an earlier
    request), checking that the signed-in account is still the confirmed one.
    """
    services = get_services()

    def operation() -> JsonObject:
        from mobe.core.app.invites.join import request_join

        services = get_services()
        params, owner = build_params()
        base_announce = announce or (
            verified_join_progress(
                json_output=json_output, limit_seconds=ORG_JOIN_CLI_BUDGET_SECONDS
            )
            if method == "org.join" and owner is not None
            else join_progress(json_output=json_output)
        )

        def send(
            timeout_limit: float | None,
            *,
            silent: bool,
            restore_wait: float | None = None,
        ) -> JsonObject:
            return request_join(
                services.runtime,
                method,
                params,
                announce=(lambda _: None) if silent else base_announce,
                timeout=timeout_limit,
                restore_wait=restore_wait,
            )

        def attempt(
            timeout_limit: float | None,
            *,
            silent: bool,
            restore_wait: float | None = None,
        ) -> JsonObject:
            try:
                return send(timeout_limit, silent=silent, restore_wait=restore_wait)
            except CliError as error:
                message = _INVITATION_REFUSALS.get(error.code) if method == 'org.join' else None
                if (
                    message is None
                    and method == 'org.join'
                    and error.code == 'not-a-member'
                    and isinstance(error.data, Mapping)
                    and error.data.get('reason') == 'not-invited'
                ):
                    message = _NOT_INVITED_REFUSAL
                if message is not None and error.code.startswith('INVITE_') and error.code != codes.INVITE_SUPERSEDED:
                    message += _NEW_LINK_HINT
                if message is None:
                    raise
                raise services.CliError(error.code, message, error.data) from error

        if method != "org.join" or owner is None:
            result = attempt(None, silent=False)
        else:
            result = _verified_join_loop(
                attempt,
                owner=owner,
                json_output=json_output,
                error_cls=services.CliError,
            )
        if not isinstance(result, dict):
            raise services.CliError(
                "INVALID_RESPONSE", f"{method} must return an object"
            )
        if result.get("ok", True) is True and result.get("spaceId"):
            explain_org_readiness(json_output=json_output)
        return {"ok": True, **result}

    services.runtime.execute(operation, json_output=json_output, allow_missing_home=allow_missing_home)


def _pending_fields(error: CliError) -> tuple[str | None, float | None, bool]:
    data = error.data if isinstance(error.data, Mapping) else {}
    raw_id = data.get("requestId")
    request_id = raw_id if isinstance(raw_id, str) and raw_id else None
    raw_delay = data.get("retryAfterMs")
    delay_s = raw_delay / 1000.0 if type(raw_delay) is int and raw_delay > 0 else None
    return request_id, delay_s, data.get("earlierRequest") is True


class _JoinAttempt(Protocol):
    def __call__(
        self,
        timeout_limit: float | None,
        *,
        silent: bool,
        restore_wait: float | None = None,
    ) -> JsonObject: ...


def _verified_join_loop(
    attempt: _JoinAttempt,
    *,
    owner: str,
    json_output: bool,
    error_cls: type[CliError],
) -> JsonObject:
    total_budget = ORG_JOIN_CLI_BUDGET_SECONDS
    started_at = monotonic()
    deadline = started_at + total_budget
    first_call = True
    awaited_earlier = False
    seen_pending = False
    attempt_sent = False
    expected_request_id: str | None = None
    last_pending_notice_at: float | None = None
    last_pending_error: CliError | None = None
    silent_next = False

    def limit_error(source: CliError | None) -> CliError:
        message = PENDING_LIMIT_STOPPED if seen_pending else PENDING_LIMIT_NOT_SUBMITTED
        data = source.data if source is not None else None
        return error_cls(codes.REQUEST_PENDING, message, data)

    def transport_error(source: IpcTimeoutError | DaemonDisconnectedError) -> Exception:
        raw_data = getattr(source, "data", None)
        data = (
            raw_data
            if isinstance(raw_data, dict)
            else (last_pending_error.data if last_pending_error is not None else None)
        )
        if isinstance(source, IpcTimeoutError):
            if seen_pending:
                message = PENDING_TRANSPORT_TIMEOUT
            elif attempt_sent:
                message = PENDING_TRANSPORT_TIMEOUT_UNCERTAIN
            else:
                message = PENDING_TRANSPORT_TIMEOUT_NOT_SUBMITTED
            return IpcTimeoutError(message, data)
        if seen_pending:
            message = PENDING_DISCONNECTED
        elif attempt_sent:
            message = PENDING_DISCONNECTED_UNCERTAIN
        else:
            message = PENDING_DISCONNECTED_NOT_SUBMITTED
        return DaemonDisconnectedError(message, data)

    def check_confirmed_owner(suffix: str, fallback: CliError | None) -> None:
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise limit_error(fallback)
            try:
                _require_confirmed_owner(owner, suffix=suffix, budget=remaining)
                return
            except (IpcTimeoutError, DaemonDisconnectedError) as transport_err:
                raise transport_error(transport_err) from transport_err
            except DaemonRestoringError:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise limit_error(fallback)
                sleep(min(RESTORE_POLL_INTERVAL_S, remaining))

    try:
        while True:
            now = started_at if first_call else monotonic()
            first_call = False
            remaining = deadline - now
            if remaining <= 0:
                raise limit_error(last_pending_error)
            prev_attempt_sent = attempt_sent
            attempt_sent = True
            try:
                return attempt(
                    min(total_budget, remaining), silent=silent_next, restore_wait=0.0
                )
            except DaemonRestoringError:
                attempt_sent = prev_attempt_sent
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise limit_error(last_pending_error)
                sleep(min(RESTORE_POLL_INTERVAL_S, remaining))
                silent_next = True
                continue
            except (IpcTimeoutError, DaemonDisconnectedError) as error:
                raise transport_error(error) from error
            except CliError as error:
                if error.code != codes.REQUEST_PENDING:
                    raise
                request_id, delay_s, is_earlier = _pending_fields(error)
                if is_earlier:
                    if awaited_earlier or delay_s is None:
                        raise
                    awaited_earlier = True
                    seen_pending = False
                    attempt_sent = False
                    expected_request_id = None
                    last_pending_error = None
                    wait_s = min(delay_s, total_budget)
                    deadline = max(deadline, monotonic() + EARLIER_REQUEST_FLOOR_S) + wait_s
                    announce_earlier_request(wait_s, json_output=json_output)
                    sleep(wait_s)
                    check_confirmed_owner(INVITATION_NOT_SUBMITTED, error)
                    silent_next = False
                    continue

                if request_id is None or delay_s is None:
                    raise
                if expected_request_id is None:
                    expected_request_id = request_id
                elif request_id != expected_request_id:
                    raise

                seen_pending = True
                last_pending_error = error
                now = monotonic()
                remaining = deadline - now
                if remaining <= 0 or delay_s >= remaining:
                    raise limit_error(error) from error

                if (
                    last_pending_notice_at is None
                    or (now - last_pending_notice_at) >= PENDING_NOTICE_INTERVAL_S
                ):
                    announce_waiting_for_owner(json_output=json_output)
                    last_pending_notice_at = now

                sleep(delay_s)
                check_confirmed_owner(INVITATION_PENDING_IN_FLIGHT, error)
                silent_next = True
    except KeyboardInterrupt:
        announce_pending_interrupted(
            json_output=json_output,
            pending_seen=seen_pending,
            attempt_sent=attempt_sent,
        )
        raise


def _invitation_status(
    *, suffix: str = INVITATION_NOT_SUBMITTED, budget: float | None = None
) -> JsonObject:
    services = get_services()
    try:
        limits = (
            {}
            if budget is None
            else {'timeout': min(STATUS_CHECK_TIMEOUT_S, budget), 'restore_wait': 0.0}
        )
        status = services.runtime.request('onboarding.status', {}, **limits)
    except (IpcTimeoutError, DaemonDisconnectedError, DaemonRestoringError):
        if budget is None:
            notice('请检查登录状态。' + suffix)
        raise
    except (CliError, RuntimeError, OSError):
        notice('请检查登录状态。' + suffix)
        raise
    if not isinstance(status, dict) or type(status.get('authenticated')) is not bool:
        raise CliError('INVALID_RESPONSE', '请检查登录状态。' + suffix)
    return status


def _ready_owner(status: JsonObject, *, suffix: str = INVITATION_NOT_SUBMITTED) -> str:
    owner = status.get('owner')
    if not status['authenticated'] or not isinstance(owner, str) or not owner.strip():
        raise CliError(ACCOUNT_REQUIRED, '请先运行 mobe login，再重试。' + suffix,
                       {'nextSteps': ['mobe login']})
    if status.get('phase') != 'serving' or status.get('deviceReady') is not True:
        raise CliError(codes.DEVICE_ENSURE_FAILED, '设备尚未就绪，请检查登录和 daemon 状态。' + suffix)
    return owner


def _require_confirmed_owner(
    owner: str,
    *,
    suffix: str = INVITATION_NOT_SUBMITTED,
    budget: float | None = None,
) -> None:
    """Refuse to submit when the signed-in account is no longer the confirmed one."""
    current = _invitation_status(suffix=suffix, budget=budget)
    if current.get('owner') != owner:
        raise CliError(codes.IDENTITY_CONFLICT, '当前账号已变化。' + suffix)
    _ready_owner(current, suffix=suffix)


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
        help="Accept join requests from non-members sent to this organization's address.",
    ),
    closed: bool = typer.Option(
        False,
        "--closed",
        help="Refuse join requests from non-members (existing members' new devices can still join).",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Open or close non-member join requests for an organization (owner/admin)."""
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
    """Leave an org on this machine and permanently delete its files here."""
    services = get_services()

    def operation() -> JsonObject:
        services = get_services()
        from ..removal import ConfirmationPrompt, confirmed_removal

        name = _validated_org(org)
        prompt = ConfirmationPrompt(
            question=f"Leave {name!r} on this machine?",
            unconfirmed=("CONFIRMATION_REQUIRED", "Re-run with --yes to confirm this local departure."),
            describe=lambda _: (
                f"Leave {name!r} on this machine. This permanently deletes this organization's files "
                "on this device and cannot be undone; copy the files you need elsewhere first. "
                "Files on other members' devices are not affected. "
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
