# Decision record (N6 daemon proxy CLI, 2026-12-12):
# - Expose mobe daemon proxy show, set auto|off|custom --stdin, reset, and test
#   through the existing local-operator daemon request path and CliResult output
#   boundary; the daemon remains sole authority for state, revision, and grammar.
# - Custom endpoints are accepted only via explicit non-TTY --stdin and never on
#   argv; validation and response errors use fixed messages with no input echo.
# - Writes perform a single daemon.proxy.set dispatch (reading daemon.proxy.get
#   first only when --expected-revision is omitted) and never retry on conflict
#   or unknown outcome.
# - mobe daemon proxy test returns typed UNSUPPORTED_CAPABILITY feedback without
#   sending a daemon request until N7 lands daemon.proxy.test.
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

_ENDPOINT_CAP_BYTES = 512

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


@proxy_app.command("test")
def daemon_proxy_test(
    expected_revision: int | None = typer.Option(
        None,
        "--expected-revision",
        help="Expected saved proxy revision to test once link testing is available.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Test the saved daemon proxy route once link testing is available."""
    services = get_services()

    def operation() -> CliResult:
        require_operator_shell(services, "daemon proxy")
        _validate_expected_revision(services, expected_revision)
        raise services.CliError(
            codes.UNSUPPORTED_CAPABILITY,
            "Daemon proxy link test is not available yet.",
            {"feature": "daemon.proxy.test", "available": False},
        )

    services.runtime.execute(operation, json_output=json_output, ensure_daemon=False)


__all__ = ["proxy_app", "proxy_set_app"]
