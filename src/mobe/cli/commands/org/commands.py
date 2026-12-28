"""``mobe org`` organization document commands.

The command bodies for the ``context`` and ``member`` subfamilies live in
their own subpackages; this module owns the two groups, daemon-backed org
selector resolution, the helpers the subpackages reach back for, and registers every subcommand
callable once -- in the historical order, so the generated command inventory
changes only the attributed module.
"""

from __future__ import annotations

from collections.abc import Mapping
from getpass import getpass
import sys
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import typer

from mobe.error import codes
from mobe.identity import ORG_SPACE_PREFIX
from mobe.kernel import MOBEHomeNotInitialized, account_invitation_payload, ipc_errors
from mobe.cli.commands.common.groups import group
from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.common.support import JsonObject
from mobe.cli.commands.org.acl import acl_app
from mobe.cli.commands.org.authority import (
    org_migration_status,
    org_pin_authority,
)
from mobe.cli.commands.org.context import commands as context_commands
from mobe.cli.commands.org.maintenance import org_repin
from mobe.cli.commands.org.member import commands as member_commands
from mobe.cli.commands.org.member.render import explain_org_discovery, explain_org_readiness
from mobe.cli.output import CliResult, render_generic


org_app = group(
    help=(
        "Inspect and locally adopt organization context, and manage org "
        "membership over the Tailcat directory. Adoption is a local owner "
        "decision: the mesh can only stage candidates, and only "
        "`org context import <file>` fills the single accepted slot."
        " `org context validate` checks the accepted bytes against their "
        "adoption record and orgfs publish marker before or after a hand edit."
    )
)
org_app.add_typer(acl_app, name="acl")
org_app.command('repin')(org_repin)
org_app.command('pin-authority')(org_pin_authority)
org_app.command('migration-status')(org_migration_status)

context_app = group(
    help=(
        "Inspect, validate, and locally adopt the organization context document. "
        "`fetch` stages candidates; `import` is the single owner-adopted slot; "
        "`show`/`status` read what this node has accepted; `validate` checks "
        "the fenced YAML and the accepted slot's adoption state."
    )
)
org_app.add_typer(context_app, name="context")

context_app.command("validate")(context_commands.org_context_validate)

# `org group invite` is the spelling callers have used; keep it as an alias of
# `org invite` rather than a second implementation.  Registering the SAME
# callable means the two entry points cannot drift apart.
group_app = group(help="Alias group for organization subcommands.")


# -- org network lifecycle (tailnet cutover §4.4; IPC org.*, W-D §4.3) -------


def _request_resolved_org(value: str) -> JsonObject:
    services = get_services()
    result = services.runtime.request("org.resolve", {"org": value})
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("org"), str)
        or not result["org"]
    ):
        raise services.CliError(
            "INVALID_RESPONSE", "org.resolve must return a canonical org"
        )
    return result


def _resolve_org(value: str) -> JsonObject:
    services = get_services()
    result = _request_resolved_org(value)
    if not isinstance(result.get("spaceId"), str) or not result["spaceId"]:
        raise services.CliError(
            "INVALID_RESPONSE", "org.resolve must return a spaceId"
        )
    return result


def _validated_org(value: str) -> str:
    """Resolve one selector through the daemon and return its canonical org ID."""
    return _request_resolved_org(value)["org"]


def _repair_org(value: str) -> str:
    services = get_services()
    prefix = ORG_SPACE_PREFIX
    try:
        space_id = UUID(value[len(prefix) :]) if value.startswith(prefix) else None
    except ValueError:
        space_id = None
    if (
        space_id is None
        or space_id.version != 4
        or value != f"{prefix}{space_id}"
    ):
        raise services.CliError(
            codes.INVALID_ARGUMENT,
            "org repair requires a canonical group-UUID organization ID; "
            "run mobe org repair without an ID to list incomplete creations",
        )
    return value


_RESUME_HINT = (
    "An interrupted deletion can be continued with the full organization UUID."
)


def _validated_org_for_resume(value: str) -> tuple[str, Exception | None]:
    """Resolve an active org, or preserve an exact UUID for lifecycle resume."""
    services = get_services()
    try:
        return _validated_org(value), None
    except services.CliError as error:
        if error.code != codes.INVALID_ARGUMENT:
            raise
        candidate = (
            value if value.startswith(ORG_SPACE_PREFIX) else f"{ORG_SPACE_PREFIX}{value}"
        )
        try:
            candidate = _repair_org(candidate)
        except services.CliError:
            raise services.CliError(error.code, f"{error}. {_RESUME_HINT}", error.data)
        listing = services.runtime.request("org.list")
        if isinstance(listing, dict):
            rows = listing.get("orgs")
            space_id = candidate.removeprefix(ORG_SPACE_PREFIX)
            if isinstance(rows, list) and any(
                isinstance(row, dict)
                and row.get("org") in {candidate, value}
                or isinstance(row, dict)
                and row.get("spaceId") == space_id
                for row in rows
            ):
                raise error
            left = listing.get("leftOrgs")
            if isinstance(left, list) and candidate in left:
                raise error
        return candidate, error


@org_app.command("create")
def org_create(
    name: str = typer.Argument(..., help="Display name for the new organization."),
    parent: str | None = typer.Option(
        None,
        "--parent",
        help="Optional parent organization selector for creating a sub-org.",
    ),
    space_id: str | None = typer.Option(
        None,
        "--space-id",
        help="Stable UUID for this create intent; reuse it after an unknown outcome.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Create local org spaces, then initialize Tailcat and publish when available."""
    services = get_services()

    def operation() -> JsonObject:
        services = get_services()
        retry_space_id = space_id or str(services.uuid4())
        payload: JsonObject = {"name": name, "spaceId": retry_space_id}
        if parent is not None:
            payload["parent"] = _validated_org(parent)
        try:
            result = services.runtime.request("org.create", payload)
            if not isinstance(result, dict):
                raise services.CliError("INVALID_RESPONSE", "org.create must return an object")
        except (services.CliError, ipc_errors.TransientDaemonError, OSError) as error:
            if getattr(error, "before_send", False):
                raise
            code = getattr(error, "code", codes.SUBMIT_OUTCOME_UNKNOWN)
            data = getattr(error, "data", None)
            retry_data = dict(data) if isinstance(data, dict) else {}
            pending_claim = code == "unavailable" and retry_data.get("leg") == "org-registry-claim"
            if code == "unavailable" and retry_data.get("leg") == "login-busy":
                raise services.CliError(
                    code, f"{error}。重试时加上 --space-id {retry_space_id} 可继续这次创建",
                    {**retry_data, "spaceId": retry_space_id},
                ) from error
            unknown = pending_claim or code in (
                codes.DAEMON_DISCONNECTED,
                codes.IPC_TIMEOUT,
                codes.SUBMIT_OUTCOME_UNKNOWN,
                codes.MEMBERSHIP_SIDECAR_TIMEOUT,
                ipc_errors.ORG_ACTOR_TIMEOUT,
            )
            if not unknown and space_id is not None:
                raise
            message = (
                "org.create outcome is unknown; retry the same intent with "
                f"--space-id {retry_space_id}"
                if unknown and "commitState" not in retry_data
                else f"{error} (to repeat this create, add --space-id {retry_space_id})"
            )
            retry_data["spaceId"] = retry_space_id
            raise services.CliError(
                codes.SUBMIT_OUTCOME_UNKNOWN if unknown and not pending_claim else code,
                message,
                retry_data,
            ) from error
        published = result.get("published", result.get("devicePublished"))
        local_create = result.get("tailnetInitialized") is False
        return {"ok": local_create or published is not False, **result}

    services.runtime.execute(operation, json_output=json_output)


@org_app.command("resolve")
def org_resolve(
    org: str = typer.Argument(
        ...,
        help=(
            "Use a full UUID or group-UUID. For duplicate names, use id: followed by "
            "at least 8 UUID characters. Use name: to match a literal display name."
        ),
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Resolve an organization selector without changing the current selection."""
    services = get_services()

    def operation() -> CliResult:
        result = services.runtime.request("org.resolve", {"org": org})
        if not isinstance(result, dict):
            raise services.CliError("INVALID_RESPONSE", "org.resolve must return an object")
        return CliResult(result, render=render_generic)

    services.runtime.execute(operation, json_output=json_output)


@org_app.command("authority")
def org_authority(
    org: str = typer.Argument(..., help="Root organization selector."),
    policy: str | None = typer.Option(None, "--policy", help="same-account-auto or owner-grant"),
    add: str | None = typer.Option(None, "--add", help="Active device ID to appoint."),
    remove: str | None = typer.Option(None, "--remove", help="Device ID to demote. Combine with --add to transfer."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Set the root policy or transfer authority as owner. Keep at least one authority device."""
    services = get_services()

    def operation() -> CliResult:
        resolved = _resolve_org(org)
        params = {"org": resolved["org"]}
        for key, value in (("policy", policy), ("add", add), ("remove", remove)):
            if value is not None:
                params[key] = value
        result = services.runtime.request("org.authority.configure", params)
        if not isinstance(result, dict) or result.get("org") != resolved["org"]:
            raise services.CliError("INVALID_RESPONSE", "Authority response did not match the organization")
        return CliResult({"ok": True, **result}, render=render_generic)

    services.runtime.execute(operation, json_output=json_output)


@org_app.command("rename")
def org_rename(
    org: str = typer.Argument(..., help="Organization selector to rename."),
    name: str = typer.Argument(..., help="New display name."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Rename one resolved organization without changing its stable identity."""
    services = get_services()

    def operation() -> JsonObject:
        resolved = _resolve_org(org)
        result = services.runtime.request(
            "org.rename", {"spaceId": resolved["spaceId"], "name": name}
        )
        if not isinstance(result, dict):
            raise services.CliError("INVALID_RESPONSE", "org.rename must return an object")
        return {"ok": True, **result}

    services.runtime.execute(operation, json_output=json_output)


@org_app.command("repair")
def org_repair(
    org: str | None = typer.Argument(
        None,
        help="Optional canonical group-UUID; omitted scans all incomplete creations.",
    ),
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Resume repairable creator-owned creations. Default is dry-run.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Preview incomplete org creations, or resume them with --apply."""
    services = get_services()

    def render(data: Mapping[str, Any]) -> str:
        output = render_generic(data)
        candidates = data.get("candidates")
        if isinstance(candidates, list) and any(
            isinstance(candidate, Mapping)
            and candidate.get("reason") in ("refused-acl-space", "acl-recovery-unavailable")
            for candidate in candidates
        ):
            return f"{output}\nRepair the storage and restart the daemon before retrying."
        return output

    def operation() -> CliResult:
        params: JsonObject = {"apply": apply}
        if org is not None:
            params["org"] = _repair_org(org)
        result = services.runtime.request("org.repair", params)
        if not isinstance(result, dict):
            raise services.CliError("INVALID_RESPONSE", "org.repair must return an object")
        return CliResult({"ok": True, **result}, render=render)

    services.runtime.execute(operation, json_output=json_output)


# -- member subcommands (bodies in ``org/member``) ---------------------------

request_policy_app = group(
    help="Manage whether an organization accepts join requests from non-members."
)
request_policy_app.command("set")(member_commands.org_request_policy_set)

org_app.command("invite")(member_commands.org_invite)
org_app.command("join")(member_commands.org_join)
org_app.command("address")(member_commands.org_address)
org_app.command("request")(member_commands.org_request)
org_app.add_typer(request_policy_app, name="request-policy")
org_app.command("leave")(member_commands.org_leave)
org_app.command("remove")(member_commands.org_remove)
group_app.command("invite")(member_commands.org_invite)
org_app.add_typer(group_app, name="group")


def _is_account_invitation(invitation: str) -> bool:
    return account_invitation_payload(invitation) is not None


def _home_is_initialized() -> bool:
    try:
        get_services().require_initialized_mobe_home()
    except MOBEHomeNotInitialized:
        return False
    return True


def _read_link_argument(link: str) -> str:
    """The invite link from the argument, or one line from stdin for '-'."""
    services = get_services()

    text = link
    if text == "-":
        text = (getpass('邀请码或邀请链接（输入隐藏）：') if services._stdin_isatty() else sys.stdin.read()).strip()
    if not text:
        raise services.CliError(
            codes.INVALID_ARGUMENT, "empty invite link"
        )
    return text


def _read_address_argument(address: str) -> str:
    """The shareable organization address from the argument, or stdin for '-'."""
    services = get_services()

    text = address
    if text == "-":
        text = sys.stdin.read().strip()
    if not text.strip():
        raise services.CliError(
            codes.INVALID_ARGUMENT, "empty organization address"
        )
    return text


@org_app.command("delete")
def org_delete(
    org: str = typer.Argument(..., help='Organization selector to resolve through the daemon.'),
    yes: bool = typer.Option(
        False, "--yes", help="Confirm the deletion without an interactive prompt."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Delete an org: tombstone it, shut its tailnet down, clean up (owner only).

    Destructive and irreversible: the CLI first previews the deletion, then
    confirms the preview's exact operation. Without ``--yes`` a TTY is asked
    to confirm; a non-TTY invocation without ``--yes`` is refused with
    USER_ACTION_REQUIRED.
    """
    services = get_services()

    def render(data: JsonObject) -> str:
        summary = render_generic({key: value for key, value in data.items() if key != "mailboxClosePending"})
        if data.get("mailboxClosePending") is True:
            return f"{summary}\nMailboxes will be closed in the background."
        return summary

    def operation() -> CliResult:
        services = get_services()
        from .removal import ConfirmationPrompt, confirmed_removal

        validated_org, resolver_error = _validated_org_for_resume(org)

        def describe(preview: JsonObject) -> str:
            if preview.get("tailnetPhase") == "inherited":
                return (
                    f"Delete sub-org {validated_org!r}: tombstone it and revoke its "
                    "members; the inherited parent tailnet stays open."
                )
            devices = preview.get("deviceIds")
            count = len(devices) if isinstance(devices, list) else 0
            return (
                f"Delete org {validated_org!r}: tombstone it and shut down its "
                f"tailnet ({count} non-authority device(s))."
            )

        prompt = ConfirmationPrompt(
            question=f"Delete org {validated_org!r}?",
            unconfirmed=(
                "USER_ACTION_REQUIRED",
                f"deleting org {validated_org!r} tombstones it and shuts "
                "its tailnet down; re-run with --yes to confirm",
            ),
            declined=("DELETE_DECLINED", f"org {validated_org!r} was not deleted"),
            describe=describe,
            bind_devices=False,
            interactive=not json_output,
        )
        try:
            result = confirmed_removal(
                services, "org.delete", {"org": validated_org}, yes=yes, prompt=prompt
            )
        except services.CliError as error:
            if resolver_error is not None and error.code == "ORG_ACTION_NOT_AUTHORIZED":
                raise resolver_error
            raise
        return CliResult({"ok": True, **result}, render=render)

    services.runtime.execute(operation, json_output=json_output)


@org_app.command("use")
def org_use(
    org: str | None = typer.Argument(None, help='Active organization selector to use by default.'),
    clear: bool = typer.Option(False, "--clear", help="Clear this home's current organization."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Set or clear the daemon-owned default organization for this home."""
    services = get_services()

    def operation() -> CliResult:
        params = {**({"org": org} if org is not None else {}), **({"clear": True} if clear else {})}
        result = services.runtime.request("org.use", params)
        if not isinstance(result, dict):
            raise services.CliError("INVALID_RESPONSE", "org.use must return an object")
        return CliResult(result, render=render_generic)

    services.runtime.execute(operation, json_output=json_output)


@org_app.command("list")
def org_list(
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """List organizations with kind, role, current selection, and state."""
    services = get_services()

    def operation() -> CliResult:
        services = get_services()
        result = services.runtime.request("org.list")
        if not isinstance(result, dict):
            raise services.CliError("INVALID_RESPONSE", "org.list must return an object")
        rows = result.get("orgs")
        if isinstance(rows, list) and any(
            isinstance(row, dict) and row.get("state") == "partial" for row in rows
        ):
            explain_org_readiness(json_output=json_output)
        if isinstance(rows, list) and (not rows or any(
            isinstance(row, dict) and row.get("state") == "waiting-for-sync" for row in rows
        )):
            explain_org_discovery(waiting=bool(rows), json_output=json_output)
        return CliResult(
            {"ok": True, **result},
            render=lambda data: render_generic(
                {key: value for key, value in data.items() if key != "notices"}
            ),
        )

    services.runtime.execute(operation, json_output=json_output)


@org_app.command("network")
def org_network(
    org: str | None = typer.Argument(
        None, help='Organization selector; omit for every org this node belongs to.'
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Show directory members/devices, mapped peers and sidecar status.

    Three panes, each labelled with its source: the OrgFS directory, the
    forwarding sidecar's mapped peers, and the sidecar status.
    """
    services = get_services()

    def operation() -> CliResult:
        services = get_services()
        params: JsonObject = {}
        if org is not None:
            params["org"] = _validated_org(org)
        result = services.runtime.request("org.network", params)
        if not isinstance(result, dict):
            raise services.CliError("INVALID_RESPONSE", "org.network must return an object")
        return CliResult(
            {"ok": True, **result},
            render=lambda data: render_generic({key: value for key, value in data.items() if key != "notices"}),
        )

    services.runtime.execute(operation, json_output=json_output)


# -- org-context document commands (unchanged semantics) ---------------------

context_app.command("show")(context_commands.org_show)
context_app.command("status")(context_commands.org_status)
context_app.command("fetch")(context_commands.org_fetch)
context_app.command("import")(context_commands.org_import)


def _org_context_documents() -> Any:
    """Resolve the local org-context document helpers on first use.

    These are the public daemon helpers ``org context`` reads and writes with.
    The CLI->backend import ledger is exact per file, and this module is where
    it records them, so the extracted command bodies in
    ``org/context/commands.py`` reach them through this port instead of moving
    the imports to a file the ledger does not know.
    """

    from mobe.daemon import (
        OrgContextStore,
        OrgStoreError,
        document_summary,
        parse_document,
        serialize_document,
        validate_document,
    )

    return SimpleNamespace(
        store=OrgContextStore,
        store_error=OrgStoreError,
        document_summary=document_summary,
        parse_document=parse_document,
        serialize_document=serialize_document,
        validate_document=validate_document,
        ipc_errors=ipc_errors,
    )
