"""Organization membership commands for explicit invitation, join, leave and removal."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

import typer

from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.common.support import CliError, JsonObject
from mobe.cli.commands.org.member.render import explain_org_readiness, join_progress, request_progress
from mobe.cli.output import CliResult
from mobe.error import codes


def _validated_org(value: str) -> str:
    from mobe.cli.commands.org import commands as org_commands

    return org_commands._validated_org(value)


def _read_link_argument(link: str) -> str:
    from mobe.cli.commands.org import commands as org_commands

    return org_commands._read_link_argument(link)


def _read_address_argument(address: str) -> str:
    from mobe.cli.commands.org import commands as org_commands

    return org_commands._read_address_argument(address)


def org_invite(
    org: str = typer.Argument(..., help='Organization selector to resolve through the daemon.'),
    verify_account: bool = typer.Option(
        False, "--verify-account", help="Verify the signed-in account and device before joining, including an existing member's new device.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Create a recipient-free org invite link and print it (§5.1).

    The link is a secret; ``--json`` passes the daemon fields through.
    """
    services = get_services()
    def render(result: Mapping[str, Any]) -> str:
        command = result.get("command")
        link = result["link"]
        lines = [link]
        if isinstance(command, str) and command:
            lines.append(f"或在终端执行：{command}")
        lines.append("（私发，勿贴群）")
        return "\n".join(lines)

    def operation() -> CliResult:
        services = get_services()
        result = services.runtime.request(
            "org.invite",
            {"org": _validated_org(org), **({"verifyAccount": True} if verify_account else {})},
        )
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
    'INVITE_CONSUMED': 'The invitation has already been used. Ask the organization owner for a new link.',
    codes.IDENTITY_CONFLICT: 'The account or device does not match the invitation. Check the signed-in account.',
    codes.RATE_LIMITED: 'Too many invitation checks. Wait before trying again.',
}


def _org_join_via_ipc(
    method: str,
    build_params: Callable[[], JsonObject],
    *,
    json_output: bool,
    announce: Callable[[float], None] | None = None,
) -> None:
    """Shared daemon join path for ``org join`` and one-step ``org request``."""
    services = get_services()

    def operation() -> JsonObject:
        services = get_services()
        from mobe.core.app.invites.join import request_join

        try:
            result = request_join(
                services.runtime,
                method,
                build_params(),
                announce=announce or join_progress(json_output=json_output),
            )
        except CliError as error:
            message = _INVITATION_REFUSALS.get(error.code) if method == 'org.join' else None
            if message is None:
                raise
            raise services.CliError(error.code, message, error.data) from error
        if not isinstance(result, dict):
            raise services.CliError(
                "INVALID_RESPONSE", f"{method} must return an object"
            )
        if result.get("ok", True) is True and result.get("spaceId"):
            explain_org_readiness(json_output=json_output)
        return {"ok": True, **result}

    services.runtime.execute(operation, json_output=json_output)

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
        lambda: {"link": _read_link_argument(link)},
        json_output=json_output,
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
        lambda: {"address": _read_address_argument(address)},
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
