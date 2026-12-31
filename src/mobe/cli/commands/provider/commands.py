# Decision record (C1, provider-magpie line, 2026-12-08):
# - ``mobe provider`` replaces ``mobe user provider``; the old family is deleted
#   without an alias (t1rd ruling 2026-12-08).  The daemon owns every account
#   operation; this module only builds the request and renders the answer.
# - A key never reaches argv.  A terminal gets a hidden prompt naming the
#   provider; a pipe needs ``--stdin`` and the shared one-line reader.  The hidden
#   answer is checked by the same rules as stdin (non-empty, at most
#   OWNER_SECRET_CAP_BYTES UTF-8 bytes, no line break).
# - The worker-shell refusal runs before any request and before reading stdin,
#   for every command here, ``--subscription`` included.
# - The shared helpers stay in ``agent/provider/commands.py``: moving them would
#   add a new dynamic-method row to the daemon-request architecture baseline,
#   which may only shrink.  ``mobe agent provider`` stays until the
#   ``agent.provider.*`` methods are retired (pending owner approval).
"""``mobe provider list|login|logout|enable|disable``: the model accounts in the gateway."""

from __future__ import annotations

from getpass import getpass
from typing import Any

import typer

from mobe.cli.commands.agent.provider.commands import (
    OWNER_SECRET_CAP_BYTES,
    read_owner_secret,
    run_owner_key_request,
)
from mobe.cli.commands.common.groups import group
from mobe.cli.commands.common.services import get_services
from mobe.cli.output import confirm
from mobe.error import codes

from . import signin

provider_app = group(help="Manage model service accounts and keys.", no_args_is_help=True)


def _render_list(data: dict[str, Any]) -> str:
    lines = []
    for row in data["providers"]:
        lines.append(row["provider"] + (" (disabled)" if not row["enabled"] else ""))
        for collection, field in [("keys", "keyId"), ("accounts", "accountId")]:
            for item in row[collection]:
                lines.append(
                    f"  {field}={item[field]}"
                    + (" (disabled)" if not item["enabled"] else "")
                )
    return "\n".join(lines) or "No model providers configured."


def _read_key(services: Any, provider: str, *, from_stdin: bool) -> str:
    if from_stdin:
        return read_owner_secret(services, requested=True, flag="--stdin")
    if not services._stdin_isatty():
        raise services.CliError(
            codes.INVALID_ARGUMENT,
            "stdin is not a terminal; pass --stdin to read the API key from it",
        )
    answer = getpass(f"API key for {provider} (input hidden): ")
    if (
        not answer
        or len(answer.encode("utf-8")) > OWNER_SECRET_CAP_BYTES
        or "\n" in answer
        or "\r" in answer
    ):
        raise services.CliError(
            codes.INVALID_ARGUMENT,
            f"the API key must be one non-empty line of at most {OWNER_SECRET_CAP_BYTES} bytes",
        )
    return answer


@provider_app.command("list")
def list_accounts(
    provider: str | None = typer.Option(
        None, "--provider", help="Show only this provider ID."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print the result as JSON."),
) -> None:
    """List configured providers and the references available for logout."""
    run_owner_key_request(
        "user.provider.list",
        lambda _: {"provider": provider} if provider else {},
        _render_list,
        json_output,
    )


@provider_app.command("login")
def login(
    provider: str = typer.Argument(
        ..., help="Gateway preset ID or configured provider ID."
    ),
    from_stdin: bool = typer.Option(
        False, "--stdin", help="Read one API key line from non-interactive stdin."
    ),
    subscription: bool = typer.Option(
        False,
        "--subscription",
        help="Sign in to a subscription account; shows a link and a code and waits.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Print the result as JSON."),
) -> None:
    """Add an API key (hidden prompt or --stdin) or sign in to a subscription."""

    if not subscription:
        run_owner_key_request(
            "user.provider.login",
            lambda services: {
                "provider": provider,
                "kind": "api-key",
                "secret": _read_key(services, provider, from_stdin=from_stdin),
            },
            lambda data: f"{data['provider']} {data['state']}",
            json_output,
        )
        return
    services = get_services()

    def operation() -> Any:
        if from_stdin:
            raise services.CliError(
                codes.INVALID_ARGUMENT, "--subscription signs in on a web page; --stdin is for API keys"
            )
        return signin.run_subscription_login(services, provider, json_output=json_output)

    services.runtime.execute(operation, json_output=json_output)


def _target_label(data: dict[str, Any]) -> str:
    for field in ("keyId", "accountId"):
        if data.get(field) is not None:
            return f"{data['provider']} {field}={data[field]}"
    return f"{data['provider']} provider"


def _render_impact(data: dict[str, Any]) -> str:
    lines = [f"{_target_label(data)} · {data['action']}"]
    for key, label in (("affected", "Will lose the selected model"), ("possible", "May be affected")):
        lines.append(label + ":")
        for row in data[key]:
            marker = " [main Agent]" if row["main"] else ""
            reason = f" ({row['reason']})" if key == "possible" else ""
            lines.append(f"  {row['agentId']} / {row['member']} · {row['model']}{marker}{reason}")
        if not data[key]:
            lines.append("  None listed")
    if any(row["main"] for row in data["affected"] + data["possible"]):
        lines.append("The main Agent may stop answering. You may need to change its model manually.")
    if not data["complete"]:
        lines.append("Some choices could not be checked. Other Agents may be affected.")
    if data["lastEnabled"] == "yes":
        lines.append("This is the last enabled entry.")
    if data["change"] == "none":
        lines.append("Already disabled.")
    if data.get("refusal"):
        lines.append(f"Cannot apply: {data['refusal']}")
    lines.append(f"Impact version: {data['impactVersion']}")
    return "\n".join(lines)


def _render_change(data: dict[str, Any]) -> str:
    if data.get("state") == "removed":
        lines = [f"Removed entry from {data['provider']}"]
    else:
        lines = [f"{_target_label(data)} {'enabled' if data['enabled'] else 'disabled'}"]
    if data.get("impactAfter") == "unknown":
        lines.append("Could not verify model availability after the change.")
    for row in data.get("unavailable", []):
        lines.append(f"Now unavailable: {row['agentId']} / {row['member']} · {row['model']}")
    return "\n".join(lines)


def _remove_credential(services: Any, target: dict[str, str], version: str | None) -> dict[str, Any]:
    payload = {**target, "impactVersion": version} if version is not None else target
    return services.runtime.request("user.provider.logout", payload)


def _set_enabled(
    services: Any, target: dict[str, str], scope: str, enabled: bool, version: str | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {**target, "scope": scope, "enabled": enabled}
    if version is not None:
        payload["impactVersion"] = version
    return services.runtime.request("user.provider.setEnabled", payload)


def _change(action, provider, wide, key, account, dry, version, yes, json_output):
    from mobe.cli.output import CliResult

    services = get_services()

    def operation():
        if sum((wide, key is not None, account is not None)) != 1:
            raise services.CliError(codes.INVALID_ARGUMENT, "Select exactly one target.")
        if action != "logout" and account is not None:
            raise services.CliError(codes.INVALID_ARGUMENT, "A subscription cannot be disabled. Use logout.")
        if dry and (yes or version is not None):
            raise services.CliError(codes.INVALID_ARGUMENT, "Preview without --yes or --impact-version.")
        if version is not None and not yes:
            raise services.CliError(codes.INVALID_ARGUMENT, "Use --yes with --impact-version.")
        target = {"provider": provider}
        if key is not None:
            target["keyId"] = key
        if account is not None:
            target["accountId"] = account
        scope = "provider" if wide else "key" if key is not None else "account"
        if not yes and not dry and (json_output or not services._stdin_isatty()):
            raise services.CliError("CONFIRMATION_REQUIRED", "Confirmation is required.")
        token = version
        if action == "disable" and yes and not token:
            raise services.CliError(codes.INVALID_ARGUMENT, "Use --dry-run first, then --impact-version and --yes.")
        if not yes:
            preview = f"{provider} {scope} {key or account or ''}"
            if action != "enable":
                impact = services.runtime.request("user.provider.impact", {**target, "scope": scope, "action": action})
                if dry:
                    return CliResult({"ok": True, **impact}, render=_render_impact)
                if impact.get("refusal"):
                    raise services.CliError(codes.MODEL_CONFIGURATION_CONFLICT, impact["refusal"])
                preview += "\n" + _render_impact(impact)
                token = impact["impactVersion"]
            if not confirm(f"Confirm {action}?", preview=preview):
                raise services.CliError("CONFIRMATION_REQUIRED", "Change canceled.")
        if action == "logout":
            result = _remove_credential(services, target, token)
        else:
            result = _set_enabled(services, target, scope, action == "enable", token)
        return CliResult({"ok": True, **result}, render=_render_change)

    services.runtime.execute(operation, json_output=json_output)


@provider_app.command("logout")
def logout(
    provider: str = typer.Argument(..., help="Configured provider ID from provider list."),
    key_id: str | None = typer.Option(None, "--key-id", help="Remove this key reference from provider list."),
    account_id: str | None = typer.Option(None, "--account-id", help="Remove this subscription account reference from provider list."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview local Agent impact without removing an entry."),
    impact_version: str | None = typer.Option(None, "--impact-version", help="Require this preview to remain current."),
    yes: bool = typer.Option(False, "--yes", help="Confirm removal without prompting."),
    json_output: bool = typer.Option(False, "--json", help="Print the result as JSON."),
) -> None:
    """Remove a single key or subscription account from a provider."""
    _change("logout", provider, False, key_id, account_id, dry_run, impact_version, yes, json_output)


@provider_app.command("disable")
def disable(
    provider: str = typer.Argument(..., help="Configured provider ID from provider list."),
    provider_wide: bool = typer.Option(False, "--provider-wide", help="Disable the whole provider."),
    key_id: str | None = typer.Option(None, "--key-id", help="Disable only this key."),
    account_id: str | None = typer.Option(None, "--account-id", help="Unsupported for subscriptions. Use logout instead."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Read the local Agent impact without disabling anything."),
    impact_version: str | None = typer.Option(None, "--impact-version", help="Require this preview to remain current."),
    yes: bool = typer.Option(False, "--yes", help="Confirm the previewed change."),
    json_output: bool = typer.Option(False, "--json", help="Print the result as JSON."),
) -> None:
    """Disable a provider or key after checking affected local Agents."""
    _change("disable", provider, provider_wide, key_id, account_id, dry_run, impact_version, yes, json_output)


@provider_app.command("enable")
def enable(
    provider: str = typer.Argument(..., help="Configured provider ID from provider list."),
    provider_wide: bool = typer.Option(False, "--provider-wide", help="Enable the whole provider."),
    key_id: str | None = typer.Option(None, "--key-id", help="Enable only this key."),
    yes: bool = typer.Option(False, "--yes", help="Confirm enabling without prompting."),
    json_output: bool = typer.Option(False, "--json", help="Print the result as JSON."),
) -> None:
    """Enable a provider or one key."""
    _change("enable", provider, provider_wide, key_id, None, False, None, yes, json_output)
