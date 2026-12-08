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
"""``mobe provider list|login|logout``: the model accounts in the gateway."""

from __future__ import annotations

from getpass import getpass
from typing import Any

import typer

from mobe.cli.commands.agent.provider.commands import (
    OWNER_SECRET_CAP_BYTES,
    read_owner_secret,
    refuse_owner_key_in_worker_shell,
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
        refuse_owner_key_in_worker_shell(services)
        if from_stdin:
            raise services.CliError(
                codes.INVALID_ARGUMENT, "--subscription signs in on a web page; --stdin is for API keys"
            )
        return signin.run_subscription_login(services, provider, json_output=json_output)

    services.runtime.execute(operation, json_output=json_output)


@provider_app.command("logout")
def logout(
    provider: str = typer.Argument(
        ..., help="Configured provider ID from provider list."
    ),
    key_id: str | None = typer.Option(
        None, "--key-id", help="Remove this key reference from provider list."
    ),
    account_id: str | None = typer.Option(
        None,
        "--account-id",
        help="Remove this subscription account reference from provider list.",
    ),
    yes: bool = typer.Option(False, "--yes", help="Confirm removal without prompting."),
    json_output: bool = typer.Option(False, "--json", help="Print the result as JSON."),
) -> None:
    """Remove a single key or subscription account from a provider."""

    def build(services: Any) -> dict[str, Any]:
        if (key_id is None) == (account_id is None):
            raise services.CliError(
                codes.INVALID_ARGUMENT,
                "Choose one --key-id or --account-id from provider list.",
            )
        field, ident = (
            ("keyId", key_id) if key_id is not None else ("accountId", account_id)
        )
        if not yes and (
            json_output
            or not services._stdin_isatty()
            or not confirm("Remove this entry?", preview=f"{provider} {field}={ident}")
        ):
            raise services.CliError(
                "CONFIRMATION_REQUIRED",
                "Removing the selected entry requires confirmation.",
            )
        return {"provider": provider, field: ident}

    run_owner_key_request(
        "user.provider.logout",
        build,
        lambda data: f"Removed entry from {data['provider']}",
        json_output,
    )
