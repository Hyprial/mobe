# Decision record (N6 daemon proxy CLI, 2026-12-12):
# - Expose mobe daemon proxy show, set auto|off|custom --stdin, reset, and test
#   through the existing local-operator daemon request path and CliResult output
#   boundary; the daemon remains sole authority for state, revision, and grammar.
# - Custom endpoints are accepted only via explicit non-TTY --stdin and never on
#   argv; validation and response errors use fixed messages with no input echo.
# - Writes perform a single daemon.proxy.set dispatch (reading daemon.proxy.get
#   first only when --expected-revision is omitted) and never retry on conflict
#   or unknown outcome.
# - N7 (2026-12-12): mobe daemon proxy test dispatches one daemon.proxy.test
#   call (reading daemon.proxy.get first only when --expected-revision is
#   omitted), validates closed bounded fields and verdict consistency, maps
#   METHOD_NOT_FOUND to UNSUPPORTED_CAPABILITY, sanitizes errors, never retries,
#   and emits ok=false (exit 1) for failed verdicts without hiding leg statuses.
"""``mobe daemon proxy`` commands for per-home daemon proxy settings."""

from __future__ import annotations

from collections.abc import Mapping
import sys
from typing import Any

import typer

from mobe.cli.commands.common.groups import group
from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.common.support import require_operator_shell
from mobe.cli.output import CliResult
from mobe.error import codes

_LEG_STATUS_TEXT = {
    "ok": "ok",
    "timeout": "timeout (timed out)",
    "tls_error": "tls_error (TLS verification failed)",
    "http_error": "http_error (HTTP error response)",
    "invalid_response": "invalid_response (invalid trace response)",
    "network_error": "network_error (network error)",
}
_LINK_UNREACHABLE = frozenset({
    codes.DAEMON_UNAVAILABLE, codes.DAEMON_DISCONNECTED, codes.IPC_TIMEOUT,
    codes.DAEMON_NOT_READY, codes.DAEMON_RESTORING,
})
_LINK_ERRORS = {
    codes.SERVICE_UNAVAILABLE: "Daemon proxy link test is unavailable.",
    codes.CALLER_NOT_AUTHORIZED: "Daemon proxy link test requires an admitted local operator.",
    codes.INVALID_ARGUMENT: "Invalid daemon proxy link test request.",
    codes.SUBMIT_OUTCOME_UNKNOWN: "Daemon proxy link test outcome is unknown.",
}

proxy_app = group(help="Inspect and configure this home's daemon proxy.")
proxy_set_app = group(help="Configure this home's daemon proxy mode and exclusions.")


def _validate_proxy_result(services: Any, result: object) -> dict[str, Any]:
    invalid = services.CliError("INVALID_RESPONSE", "Invalid daemon proxy response.")
    if not isinstance(result, dict):
        raise invalid
    fields = {"revision", "mode", "source", "noProxy"}
    if result.get("mode") == "custom":
        fields.add("endpoint")
        if not isinstance(result.get("endpoint"), str):
            raise invalid
    if set(result) != fields or type(result["revision"]) is not int:
        raise invalid
    if not isinstance(result["mode"], str) or not isinstance(result["source"], str):
        raise invalid
    entries = result["noProxy"]
    if not isinstance(entries, list) or not all(isinstance(entry, str) for entry in entries):
        raise invalid
    return result


def _render_proxy_state(data: Mapping[str, Any]) -> str:
    lines = [
        f"mode: {data.get('mode', '')}",
        f"source: {data.get('source', '')}",
        f"revision: {data.get('revision')}",
    ]
    endpoint = data.get("endpoint")
    if isinstance(endpoint, str) and endpoint:
        lines.append(f"endpoint: {endpoint}")
    no_proxy = data.get("noProxy")
    if isinstance(no_proxy, list) and no_proxy:
        lines.append(f"noProxy: {', '.join(str(item) for item in no_proxy)}")
    else:
        lines.append("noProxy: (none)")
    return "\n".join(lines)


def _validate_expected_revision(
    services: Any, expected_revision: int | None
) -> None:
    if expected_revision is not None and not 0 <= expected_revision < 2**53:
        raise services.CliError(
            codes.INVALID_ARGUMENT,
            "--expected-revision must be a non-negative integer",
        )


def _read_endpoint_stdin(services: Any, *, from_stdin: bool) -> str:
    if not from_stdin:
        raise services.CliError(
            codes.INVALID_ARGUMENT,
            "custom proxy endpoint must be read from stdin; pass --stdin",
        )
    if services._stdin_isatty():
        raise services.CliError(
            codes.INVALID_ARGUMENT,
            "custom proxy endpoint must be piped to stdin; a terminal is refused",
        )
    stream = getattr(sys.stdin, "buffer", None)
    try:
        text = sys.stdin.read() if stream is None else stream.read().decode("utf-8")
    except UnicodeDecodeError:
        raise services.CliError(
            codes.INVALID_ARGUMENT,
            "custom proxy endpoint on stdin must be valid UTF-8",
        ) from None
    return text[:-2] if text.endswith("\r\n") else text.removesuffix("\n")


def _get_proxy_state(services: Any) -> dict[str, Any]:
    result = services.runtime.request("daemon.proxy.get", {})
    return _validate_proxy_result(services, result)


def _set_proxy_state(services: Any, params: dict[str, Any]) -> dict[str, Any]:
    expected = params["expectedRevision"]
    if expected is None:
        expected = _get_proxy_state(services)["revision"]
        params["expectedRevision"] = expected
    try:
        reply = services.runtime.request("daemon.proxy.set", params)
        saved = _validate_proxy_result(services, reply)
    except services.CliError as error:
        if error.code not in ("INVALID_RESPONSE", "INVALID_JSON"):
            raise
        saved = None
    if saved is None or saved["revision"] not in (expected, expected + 1):
        raise services.CliError(
            codes.SUBMIT_OUTCOME_UNKNOWN,
            "Could not confirm the saved settings. Run mobe daemon proxy show before retrying.",
        )
    return saved


def _run_proxy_set(
    *,
    mode: str,
    no_proxy: list[str] | None,
    expected_revision: int | None,
    json_output: bool,
    from_stdin: bool | None = None,
) -> None:
    services = get_services()

    def operation() -> CliResult:
        require_operator_shell(services, "daemon proxy")
        _validate_expected_revision(services, expected_revision)
        endpoint = (
            _read_endpoint_stdin(services, from_stdin=from_stdin)
            if from_stdin is not None
            else None
        )
        params: dict[str, Any] = {
            "expectedRevision": expected_revision,
            "mode": mode,
            "noProxy": list(no_proxy) if no_proxy else [],
        }
        if endpoint is not None:
            params["endpoint"] = endpoint
        committed = _set_proxy_state(services, params)
        return CliResult({"ok": True, **committed}, render=_render_proxy_state)

    services.runtime.execute(operation, json_output=json_output)


@proxy_app.command("show")
def daemon_proxy_show(
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Show this home's saved daemon proxy settings and resolved source."""
    services = get_services()

    def operation() -> CliResult:
        require_operator_shell(services, "daemon proxy")
        state = _get_proxy_state(services)
        return CliResult({"ok": True, **state}, render=_render_proxy_state)

    services.runtime.execute(operation, json_output=json_output)


@proxy_set_app.command("auto")
def daemon_proxy_set_auto(
    no_proxy: list[str] | None = typer.Option(
        None,
        "--no-proxy",
        help="Host, leading-dot suffix, or IP literal to bypass the proxy. Repeat for multiple entries.",
    ),
    expected_revision: int | None = typer.Option(
        None,
        "--expected-revision",
        help="Expected current proxy revision; skips reading before writing.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Set daemon proxy mode to auto with optional saved exclusions."""
    _run_proxy_set(
        mode="auto",
        no_proxy=no_proxy,
        expected_revision=expected_revision,
        json_output=json_output,
    )


@proxy_set_app.command("off")
def daemon_proxy_set_off(
    no_proxy: list[str] | None = typer.Option(
        None,
        "--no-proxy",
        help="Host, leading-dot suffix, or IP literal to bypass the proxy. Repeat for multiple entries.",
    ),
    expected_revision: int | None = typer.Option(
        None,
        "--expected-revision",
        help="Expected current proxy revision; skips reading before writing.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Set daemon proxy mode to off (direct) with optional saved exclusions."""
    _run_proxy_set(
        mode="off",
        no_proxy=no_proxy,
        expected_revision=expected_revision,
        json_output=json_output,
    )


@proxy_set_app.command("custom")
def daemon_proxy_set_custom(
    from_stdin: bool = typer.Option(
        False,
        "--stdin",
        help="Read one custom proxy endpoint line from non-interactive stdin.",
    ),
    no_proxy: list[str] | None = typer.Option(
        None,
        "--no-proxy",
        help="Host, leading-dot suffix, or IP literal to bypass the proxy. Repeat for multiple entries.",
    ),
    expected_revision: int | None = typer.Option(
        None,
        "--expected-revision",
        help="Expected current proxy revision; skips reading before writing.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Set a custom daemon proxy endpoint read from stdin with optional exclusions."""
    _run_proxy_set(
        mode="custom",
        no_proxy=no_proxy,
        expected_revision=expected_revision,
        json_output=json_output,
        from_stdin=from_stdin,
    )


@proxy_app.command("reset")
def daemon_proxy_reset(
    expected_revision: int | None = typer.Option(
        None,
        "--expected-revision",
        help="Expected current proxy revision; skips reading before writing.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Reset daemon proxy settings to auto mode with no saved exclusions."""
    _run_proxy_set(
        mode="auto",
        no_proxy=[],
        expected_revision=expected_revision,
        json_output=json_output,
    )


def _is_safe_rev(value: object) -> bool:
    return type(value) is int and 0 <= value < 2**53


def _is_public_ip(value: str) -> bool:
    import ipaddress

    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return False
    if str(addr) != value or getattr(addr, "ipv4_mapped", None) is not None:
        return False
    return addr.is_global and not (
        addr.is_multicast or addr.is_private or addr.is_loopback
        or addr.is_link_local or addr.is_reserved or addr.is_unspecified
    )


def _validate_link_result(services: Any, result: object, *, expected_revision: int) -> dict[str, Any]:
    from mobe.kernel import SchemaValidator, daemon_request_declarations

    invalid = services.CliError("INVALID_RESPONSE", "Invalid daemon proxy link test response.")
    if not isinstance(result, dict) or type(result.get("revision")) is not int or result["revision"] != expected_revision:
        raise invalid
    schema = next(
        row["resultSchema"] for row in daemon_request_declarations()
        if row["name"] == "daemon.proxy.test"
    )
    if not SchemaValidator(schema).is_valid(result):
        raise invalid
    direct = result["direct"].get("exitAddress")
    through = result.get("through", {}).get("exitAddress")
    if any(address is not None and not _is_public_ip(address) for address in (direct, through)):
        raise invalid
    if direct and through and result["through"]["usedProxy"]:
        if (direct == through) != (result["verdict"] == "same_exit"):
            raise invalid
    return result


def _render_leg(label: str, leg: Mapping[str, Any]) -> str:
    parts = [_LEG_STATUS_TEXT[str(leg["status"])], f"{leg['elapsedMs']} ms", "proxy=yes" if leg["usedProxy"] else "proxy=no"]
    if isinstance(leg.get("exitAddress"), str):
        parts.append(f"exit={leg['exitAddress']}")
    if isinstance(leg.get("location"), str):
        parts.append(f"location={leg['location']}")
    return f"{label}: {', '.join(parts)}"


def _render_link_test(data: Mapping[str, Any]) -> str:
    route, verdict, direct = str(data["route"]), str(data["verdict"]), data["direct"]
    direct_ok = direct.get("status") == "ok"
    summary = {
        "direct": "direct (direct route reached Cloudflare trace)",
        "working": "working (proxy route verified)" if direct_ok else "working (proxy route verified, direct control failed)",
        "same_exit": "same_exit (proxy route verified, exit matches direct control)",
        "bypassed": "bypassed (this request did not use proxy tunneling)",
        "failed": (
            "failed (proxy leg failed, direct control succeeded)" if direct_ok else "failed (proxy leg failed)"
        ) if route == "proxy" else "failed (direct route failed)",
    }[verdict]
    lines = [f"route: {route}", f"revision: {data['revision']}", f"verdict: {summary}"]
    if route == "proxy":
        lines.extend((_render_leg("proxy", data["through"]), _render_leg("direct control", direct)))
    else:
        lines.append(_render_leg("direct", direct))
    return "\n".join(lines)


def _sanitize_link_error(services: Any, error: Exception) -> Exception:
    code = getattr(error, "code", None)
    if code in (codes.METHOD_NOT_FOUND, codes.UNSUPPORTED_CAPABILITY):
        return services.CliError(
            codes.UNSUPPORTED_CAPABILITY,
            "Daemon proxy link test is not available on this daemon.",
            {"feature": "daemon.proxy.test", "available": False},
        )
    if code == codes.PROXY_REVISION_CONFLICT:
        raw = getattr(error, "data", None)
        cur = raw.get("currentRevision") if isinstance(raw, Mapping) else None
        return services.CliError(
            codes.PROXY_REVISION_CONFLICT,
            "Daemon proxy settings changed. Reload and try again.",
            {"currentRevision": cur} if _is_safe_rev(cur) else None,
        )
    if code == "INVALID_RESPONSE":
        return services.CliError("INVALID_RESPONSE", "Invalid daemon proxy link test response.")
    if code in _LINK_UNREACHABLE:
        return services.CliError(code, "Daemon proxy link test could not reach the daemon.")
    if isinstance(code, str) and code in _LINK_ERRORS:
        return services.CliError(code, _LINK_ERRORS[code])
    return services.CliError(
        code if isinstance(code, str) and code in codes.ALL_CODES else codes.DAEMON_ERROR,
        "Daemon proxy link test failed.",
    )


def _test_proxy_link(services: Any, expected_revision: int) -> dict[str, Any]:
    result = services.runtime.request("daemon.proxy.test", {"expectedRevision": expected_revision})
    return _validate_link_result(services, result, expected_revision=expected_revision)


@proxy_app.command("test")
def daemon_proxy_test(
    expected_revision: int | None = typer.Option(
        None,
        "--expected-revision",
        help="Test this saved revision without first reading current settings.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Test the saved daemon proxy link against Cloudflare's public HTTPS trace.

    Running this command explicitly authorizes bounded HTTPS checks to
    Cloudflare's fixed public trace destination. When a proxy route is active,
    it compares the proxy leg against an independent direct control leg.
    Results are transient and are not saved.
    """
    services = get_services()

    def operation() -> CliResult:
        require_operator_shell(services, "daemon proxy")
        _validate_expected_revision(services, expected_revision)
        try:
            revision = expected_revision
            if revision is None:
                revision = _get_proxy_state(services)["revision"]
            outcome = _test_proxy_link(services, revision)
        except Exception as error:
            raise _sanitize_link_error(services, error) from None
        return CliResult({"ok": outcome["verdict"] != "failed", **outcome}, render=_render_link_test)

    services.runtime.execute(operation, json_output=json_output)


__all__ = ["proxy_app", "proxy_set_app"]
