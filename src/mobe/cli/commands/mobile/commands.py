"""``mobe mobile`` pairing, status, confirmation, and revocation commands."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any

import typer

from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.mobile import mobile_app
from mobe.cli.output import CliResult
from mobe.error import codes as error_codes


def _fmt_exp(ms: object) -> str:
    if type(ms) is not int:
        return str(ms)
    return f"{datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} ({ms})"


def _render_pair(data: Mapping[str, Any]) -> str:
    return "\n".join([
        "mobe mobile pair",
        f"targetHost:  {data.get('targetHost', '')}",
        f"shortCode:   {data.get('shortCode', '')}",
        f"expiresAt:   {_fmt_exp(data.get('expiresAtMs'))}",
        f"introCode:   {data.get('introCode', '')}",
        f"pairingCode: {data.get('pairingCode', '')}",
    ])


def _render_status(data: Mapping[str, Any]) -> str:
    lines = [
        "mobe mobile status",
        f"targetHost: {data.get('targetHost') or '(unavailable)'}",
        f"generation: {data.get('generation', 0)}",
    ]
    p = data.get("pending")
    if isinstance(p, Mapping):
        lines.append(
            f"pending: status={p.get('status')} installationName={p.get('installationName') or '(waiting)'} "
            f"clientPublic={p.get('clientPublic') or '(waiting)'} expiresAt={_fmt_exp(p.get('expiresAtMs'))}"
        )
    else:
        lines.append("pending: none")
    bindings = data.get("bindings")
    if isinstance(bindings, list) and bindings:
        lines.append(f"bindings ({len(bindings)}):")
        lines.extend(
            f"  {b.get('bindingId')}  {b.get('status')}  {b.get('installationName')}  {b.get('clientPublic')}"
            for b in bindings if isinstance(b, Mapping)
        )
    else:
        lines.append("bindings: none")
    return "\n".join(lines)


def _render_confirm(data: Mapping[str, Any]) -> str:
    return "\n".join([
        "mobe mobile confirm",
        f"status:           {data.get('status', '')}",
        f"targetHost:       {data.get('targetHost', '')}",
        f"installationName: {data.get('installationName', '')}",
        f"clientPublic:     {data.get('clientPublic', '')}",
        f"expiresAt:        {_fmt_exp(data.get('expiresAtMs'))}",
    ])


def _render_revoke(data: Mapping[str, Any]) -> str:
    return "\n".join([
        "mobe mobile revoke",
        f"revoked:      {data.get('revoked', False)}",
        f"bindingId:    {data.get('bindingId', '')}",
        f"clientPublic: {data.get('clientPublic', '')}",
        f"generation:   {data.get('generation', 0)}",
    ])


def _wrap(result: object, method: str, render: Callable[[Mapping[str, Any]], str]) -> CliResult:
    if not isinstance(result, dict):
        raise get_services().CliError("INVALID_RESPONSE", f"daemon {method} result must be an object")
    return CliResult({"ok": True, **result}, render=render)


@mobile_app.command("pair")
def mobile_pair(
    port: int | None = typer.Option(None, "--port", min=1024, max=65535, help="Tailcat port for mobile ingress (default 7449)."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Create a mobile pairing session and activate the mobile Tailcat ingress port."""

    services = get_services()
    services.runtime.execute(
        lambda: _wrap(
            services.runtime.request("mobile.pair.create", {"port": port} if port is not None else {}),
            "mobile.pair.create", _render_pair,
        ),
        json_output=json_output,
    )


@mobile_app.command("status")
def mobile_status(json_output: bool = typer.Option(False, "--json", help="Emit JSON only.")) -> None:
    """Show the current mobile pairing state and paired mobile devices."""

    services = get_services()
    services.runtime.execute(
        lambda: _wrap(services.runtime.request("mobile.pair.status", {}), "mobile.pair.status", _render_status),
        json_output=json_output,
    )


@mobile_app.command("confirm")
def mobile_confirm(
    client_public: str = typer.Argument(..., help="Pending mobile client nodekey to confirm."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Confirm a pending mobile pairing request for the specified client nodekey."""

    services = get_services()
    services.runtime.execute(
        lambda: _wrap(
            services.runtime.request("mobile.pair.confirm", {"clientPublic": client_public}),
            "mobile.pair.confirm", _render_confirm,
        ),
        json_output=json_output,
    )


@mobile_app.command("revoke")
def mobile_revoke(
    binding_id: str | None = typer.Option(None, "--binding-id", help="Binding identifier to revoke."),
    client_public: str | None = typer.Option(None, "--client-public", help="Mobile client nodekey to revoke."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Revoke a paired mobile device binding."""

    services = get_services()

    def operation() -> CliResult:
        params: dict[str, Any] = {}
        if binding_id is not None:
            params["bindingId"] = binding_id
        if client_public is not None:
            params["clientPublic"] = client_public
        if not params:
            raise services.CliError(error_codes.INVALID_ARGUMENT, "specify --binding-id or --client-public")
        return _wrap(services.runtime.request("mobile.pair.revoke", params), "mobile.pair.revoke", _render_revoke)

    services.runtime.execute(operation, json_output=json_output)
