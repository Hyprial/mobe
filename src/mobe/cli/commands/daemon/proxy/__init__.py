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
import ipaddress
import sys
from typing import Any

import typer

from mobe.cli.commands.common.groups import group
from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.common.support import require_operator_shell
from mobe.cli.output import CliResult
from mobe.error import codes

_ENDPOINT_CAP_BYTES = 512
_MAX_ELAPSED_MS = 5000
_LEG_REQUIRED = frozenset({"status", "elapsedMs", "usedProxy"})
_LEG_ALLOWED = _LEG_REQUIRED | {"exitAddress", "location"}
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


def _safe_field(value: object, limit: int) -> bool:
    return (
        isinstance(value, str) and 0 < len(value) <= limit and value.isascii()
        and value.isprintable() and not any(c in value for c in "@?#")
    )


def _validate_proxy_result(services: Any, result: object) -> dict[str, Any]:
    invalid = services.CliError("INVALID_RESPONSE", "Invalid daemon proxy response.")
    if not isinstance(result, dict):
        raise invalid
    fields = {"revision", "mode", "source", "noProxy"}
    sources = {
        "auto": ("direct", "environment", "system", "unavailable"),
        "off": ("direct",),
        "custom": ("custom",),
    }
    mode, revision = result.get("mode"), result.get("revision")
    if type(revision) is not int or not 0 <= revision < 2**53:
        raise invalid
    if not isinstance(mode, str) or result.get("source") not in sources.get(mode, ()):
        raise invalid
    if mode == "custom":
        fields.add("endpoint")
        address = result.get("endpoint")
        if not _safe_field(address, _ENDPOINT_CAP_BYTES) or not address.startswith("http://"):
            raise invalid
    entries = result.get("noProxy")
    if set(result) != fields or not isinstance(entries, list) or len(entries) > 128:
        raise invalid
    if not all(_safe_field(entry, 255) for entry in entries):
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
    if stream is not None:
        raw = stream.read(_ENDPOINT_CAP_BYTES + 3)
    else:
        raw = sys.stdin.read(_ENDPOINT_CAP_BYTES + 3).encode(
            "utf-8", "surrogatepass"
        )
    if raw.endswith(b"\r\n"):
        raw = raw[:-2]
    elif raw.endswith(b"\n"):
        raw = raw[:-1]
    if (
        not raw
        or not raw.strip()
        or len(raw) > _ENDPOINT_CAP_BYTES
        or b"@" in raw
        or b"\n" in raw
        or b"\r" in raw
    ):
        raise services.CliError(
            codes.INVALID_ARGUMENT,
            f"stdin must hold one credential-free proxy endpoint line of at most {_ENDPOINT_CAP_BYTES} bytes",
        )
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise services.CliError(
            codes.INVALID_ARGUMENT,
            "custom proxy endpoint on stdin must be valid UTF-8",
        ) from None


def _get_proxy_state(services: Any) -> dict[str, Any]:
    result = services.runtime.request("daemon.proxy.get", {})
    return _validate_proxy_result(services, result)


def _set_proxy_state(services: Any, params: dict[str, Any]) -> dict[str, Any]:
    previous = None
    if params["expectedRevision"] is None:
        previous = _get_proxy_state(services)
        params["expectedRevision"] = previous["revision"]
    expected = params["expectedRevision"]
    try:
        reply = services.runtime.request("daemon.proxy.set", params)
        saved = _validate_proxy_result(services, reply)
    except services.CliError as error:
        if error.code not in ("INVALID_RESPONSE", "INVALID_JSON"):
            raise
        saved = None
    if (
        saved is None
        or saved["mode"] != params["mode"]
        or saved["revision"] not in (expected, expected + 1)
        or (not params["noProxy"] and saved["noProxy"])
        or (
            previous is not None and saved["revision"] == expected
            and any(previous.get(k) != saved.get(k) for k in ("mode", "endpoint", "noProxy"))
        )
    ):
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
        if any("@" in entry for entry in no_proxy or []):
            raise services.CliError(codes.INVALID_ARGUMENT, "Exclusions cannot contain credentials.")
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


def _is_public_ip(value: object) -> bool:
    if not isinstance(value, str) or not 0 < len(value) <= 45 or not value.isascii():
        return False
    if "%" in value or value != value.strip():
        return False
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


def _validate_link_leg(services: Any, raw: object, *, is_direct: bool) -> dict[str, Any]:
    invalid = services.CliError("INVALID_RESPONSE", "Invalid daemon proxy link test response.")
    if not isinstance(raw, dict) or not (_LEG_REQUIRED <= set(raw) <= _LEG_ALLOWED):
        raise invalid
    status, elapsed_ms, used_proxy = raw["status"], raw["elapsedMs"], raw["usedProxy"]
    if not isinstance(status, str) or status not in _LEG_STATUS_TEXT:
        raise invalid
    if type(elapsed_ms) is not int or not 0 <= elapsed_ms <= _MAX_ELAPSED_MS:
        raise invalid
    if type(used_proxy) is not bool or (is_direct and used_proxy):
        raise invalid
    leg: dict[str, Any] = {"status": status, "elapsedMs": elapsed_ms, "usedProxy": used_proxy}
    if "exitAddress" in raw:
        if status != "ok" or not _is_public_ip(raw["exitAddress"]):
            raise invalid
        leg["exitAddress"] = raw["exitAddress"]
    if "location" in raw:
        loc = raw["location"]
        if status != "ok" or not (isinstance(loc, str) and len(loc) == 2 and loc.isascii() and loc.isalpha() and loc.isupper()):
            raise invalid
        leg["location"] = loc
    return leg


def _matches_verdict(verdict: object, direct: Mapping[str, Any], through: Mapping[str, Any] | None) -> bool:
    if through is None:
        return verdict == ("direct" if direct["status"] == "ok" else "failed")
    if through["status"] != "ok":
        return verdict == "failed"
    if not through["usedProxy"]:
        return verdict == "bypassed"
    if direct["status"] != "ok":
        return verdict == "working"
    if "exitAddress" in direct and "exitAddress" in through:
        return verdict == ("same_exit" if direct["exitAddress"] == through["exitAddress"] else "working")
    return verdict in ("working", "same_exit")


def _validate_link_result(services: Any, result: object, *, expected_revision: int) -> dict[str, Any]:
    invalid = services.CliError("INVALID_RESPONSE", "Invalid daemon proxy link test response.")
    if not isinstance(result, dict):
        raise invalid
    route, rev, verdict = result.get("route"), result.get("revision"), result.get("verdict")
    if route not in ("direct", "proxy") or not _is_safe_rev(rev) or rev != expected_revision:
        raise invalid
    expected = {"revision", "route", "direct", "verdict"} | ({"through"} if route == "proxy" else set())
    if set(result) != expected:
        raise invalid
    direct = _validate_link_leg(services, result["direct"], is_direct=True)
    through = _validate_link_leg(services, result["through"], is_direct=False) if route == "proxy" else None
    if not _matches_verdict(verdict, direct, through):
        raise invalid
    out: dict[str, Any] = {"revision": rev, "route": route, "verdict": verdict, "direct": direct}
    if through is not None:
        out["through"] = through
    return out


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
        "working": "working (proxy route verified)" if direct_ok else "working (proxy route verified; direct control failed)",
        "same_exit": "same_exit (proxy route verified; exit matches direct control)",
        "bypassed": "bypassed (proxy route bypassed; traffic did not use proxy)",
        "failed": (
            "failed (proxy leg failed; direct control succeeded)" if direct_ok else "failed (proxy leg failed)"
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
        help="Expected saved proxy revision to test; skips reading current settings first.",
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
