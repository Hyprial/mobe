"""``mobe mobile`` pairing, status, confirmation, and revocation commands.

Pairing journey (#1478, design PR #1480, a temporary reference until #1476 revises it):
``pair`` prints the short code and expiry first, then draws the daemon's ``pairingLink`` as a QR
code in the terminal (black on white half blocks with explicit ANSI colours, so a dark theme
does not invert it). The intro and pairing JSON appear only under ``--json``.

``confirm`` (t1rd ruling, 2026-12-20): without an argument it is read-only, one
``mobile.pair.status`` request that lists each waiting phone with its name, request expiry and the
daemon's short ``requestId``, plus the exact ``mobe mobile confirm <id>`` command. With an
argument it is one ``mobile.pair.confirm`` write, by ``requestId`` (8 hex digits) or by the full
``clientPublic``. No command reads and then writes, so the person sees the phone's name before
allowing it without a client-side request fan-out. The GUI dialog stays the main path.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any

import re

import segno
import typer

from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.mobile import mobile_app
from mobe.cli.output import CliResult
from mobe.error import codes as error_codes


def _fmt_exp(ms: object) -> str:
    if type(ms) is not int:
        return str(ms)
    return f"{datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} ({ms})"


_QR_ON = "\x1b[38;5;16;48;5;231m"
_QR_OFF = "\x1b[0m"
_HALF_BLOCKS = {(True, True): "\u2588", (True, False): "\u2580", (False, True): "\u2584", (False, False): " "}


def _terminal_qr(text: str) -> list[str]:
    rows = [[bool(cell) for cell in row] for row in segno.make(text, error="l", micro=False).matrix_iter(scale=1, border=2)]
    if len(rows) % 2:
        rows.append([False] * len(rows[0]))
    return [
        _QR_ON + "".join(_HALF_BLOCKS[(top, bottom)] for top, bottom in zip(rows[i], rows[i + 1])) + _QR_OFF
        for i in range(0, len(rows), 2)
    ]


def _group_short_code(code: object) -> str:
    text = str(code or "")
    return f"{text[:4]} {text[4:]}" if len(text) == 8 else text


def _render_pair(data: Mapping[str, Any]) -> str:
    lines = [
        "mobe mobile pair",
        f"short code: {_group_short_code(data.get('shortCode'))}",
        f"expires:    {_fmt_exp(data.get('expiresAtMs'))}",
        "",
    ]
    link = data.get("pairingLink")
    if isinstance(link, str) and link:
        lines.extend(_terminal_qr(link))
        lines.append("")
    lines.extend([
        "Scan the code with the mobe app on the phone, then see the phone and allow it with: mobe mobile confirm",
        "Run with --json for the intro and pairing codes.",
    ])
    return "\n".join(lines)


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


_REQUEST_ID_RE = re.compile(r"^[0-9a-f]{8}$")
_NODEKEY_RE = re.compile(r"^nodekey:[0-9a-f]{64}$")


def _waiting_phone(status: object) -> Mapping[str, Any] | None:
    pending = status.get("pending") if isinstance(status, Mapping) else None
    if not isinstance(pending, Mapping) or pending.get("status") != "PENDING_CONFIRM":
        return None
    return pending if isinstance(pending.get("clientPublic"), str) and pending.get("clientPublic") else None


def _waiting_rows(status: object) -> list[dict[str, Any]]:
    phone = _waiting_phone(status)
    if phone is None or not isinstance(phone.get("requestId"), str):
        return []
    request_id = phone["requestId"]
    return [{
        "requestId": request_id, "installationName": phone.get("installationName"),
        "expiresAtMs": phone.get("expiresAtMs"), "command": f"mobe mobile confirm {request_id}",
    }]


def _render_waiting(data: Mapping[str, Any]) -> str:
    rows = data.get("waiting") or []
    if not rows:
        return "No phone is waiting. Run mobe mobile pair and scan the code with the mobe app on the phone."
    lines = ["Phones waiting to connect to this computer:"]
    for row in rows:
        lines += [
            "",
            f"  {row.get('installationName') or '(unnamed phone)'}",
            f"  id:      {row.get('requestId')}",
            f"  expires: {_fmt_exp(row.get('expiresAtMs'))}",
            f"  allow:   {row.get('command')}",
        ]
    return "\n".join(lines)


@mobile_app.command("confirm")
def mobile_confirm(
    phone: str | None = typer.Argument(None, help="Short id from 'mobe mobile confirm' (8 hex digits) or the full client nodekey; omit to list waiting phones."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """List phones waiting to pair, or allow one by its short id."""

    services = get_services()
    operation = _list_waiting if phone is None else (lambda: _allow_phone(phone))
    services.runtime.execute(operation, json_output=json_output)


def _list_waiting() -> CliResult:
    status = get_services().runtime.request("mobile.pair.status", {})
    return CliResult({"ok": True, "waiting": _waiting_rows(status)}, render=_render_waiting)


def _allow_phone(phone: str) -> CliResult:
    services = get_services()
    if _REQUEST_ID_RE.match(phone):
        params = {"requestId": phone}
    elif _NODEKEY_RE.match(phone):
        params = {"clientPublic": phone}
    else:
        raise services.CliError(error_codes.INVALID_ARGUMENT, "give the 8-digit id that 'mobe mobile confirm' lists, or the full nodekey")
    return _wrap(services.runtime.request("mobile.pair.confirm", params), "mobile.pair.confirm", _render_confirm)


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
