# Decision record (E2E-034 login failure reason redaction, 2026-12-11):
# - Isolates redacted login-reason formatting, BetterAuth approval failure
#   detail formatting, and Cloudflare edge-challenge detection from
#   _org_network_membership_auth.py so every E2E-034 helper stays well under
#   the 1000-line structural limit.
# - Strict allowlist redaction: only structured codes, states, HTTP status
#   integers (100..599), RFC 6749 / RFC 8628 OAuth error codes, CLI exit codes,
#   and derived challenge/approval flags may be emitted; any off-allowlist value
#   becomes [redacted], and free-text fields (error, description, message,
#   nextSteps, issuer URLs, account values) are never read or printed.
"""Redacted login failure, approval failure, and edge-challenge details for E2E-034."""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Mapping
from typing import Any

from mobe.core.domain.cells.kinds.user.interface import OrgRegistryUnavailable
from mobe.kernel import daemon_request_once

REDACTED = "[redacted]"
_UPPER_CODE_RE = re.compile(r"[A-Z][A-Z0-9_]{1,63}", re.ASCII)
_LOWER_TOKEN_RE = re.compile(r"[a-z][a-z-]{0,31}", re.ASCII)
OAUTH_ERROR_ALLOWLIST = frozenset({
    "authorization_pending",
    "slow_down",
    "access_denied",
    "expired_token",
    "invalid_grant",
    "invalid_client",
    "invalid_request",
    "invalid_scope",
    "unauthorized_client",
    "unsupported_grant_type",
    "server_error",
    "temporarily_unavailable",
})


def sanitize_upper_code(value: object) -> str:
    """Return value if it full-matches [A-Z][A-Z0-9_]{1,63}, else [redacted]."""

    if isinstance(value, str) and _UPPER_CODE_RE.fullmatch(value) is not None:
        return value
    return REDACTED


def sanitize_lower_token(value: object) -> str:
    """Return value if it full-matches [a-z][a-z-]{0,31}, else [redacted]."""

    if isinstance(value, str) and _LOWER_TOKEN_RE.fullmatch(value) is not None:
        return value
    return REDACTED


def sanitize_http_status(value: object) -> str:
    """Return decimal status when value is an int in 100..599, else [redacted]."""

    if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
        return str(value)
    return REDACTED


def sanitize_oauth_error(value: object) -> str:
    """Return value if it is an allowlisted RFC 6749/8628 error code, else [redacted]."""

    if isinstance(value, str) and value in OAUTH_ERROR_ALLOWLIST:
        return value
    return REDACTED


def sanitize_bool_token(value: object) -> str:
    """Return 'true' or 'false' for booleans, else [redacted]."""

    if isinstance(value, bool):
        return "true" if value else "false"
    return REDACTED


def _parse_json_object(stdout: str | None) -> tuple[str, dict[str, Any] | None]:
    if stdout is None or not stdout.strip():
        return "empty", None
    try:
        parsed = json.loads(stdout)
    except (ValueError, RecursionError):
        return "not-json", None
    if not isinstance(parsed, dict):
        return "not-json", None
    return "json", parsed


def format_login_timeout_detail(*, challenge_seen: bool, approval_done: bool) -> str:
    """Format redacted challenge/approval state tokens for LOGIN_TIMEOUT."""

    challenge = "seen" if challenge_seen else "absent"
    approval = "done" if approval_done else "not-run"
    return f"challenge={challenge} approval={approval}"


def format_login_failure_detail(
    stdout: str | None,
    returncode: int | None,
    *,
    challenge_seen: bool,
    approval_done: bool,
) -> str:
    """Format redacted key=value tokens for a failed mobe login CLI answer."""

    output_kind, payload = _parse_json_object(stdout)
    tokens: list[str] = []

    if payload is not None:
        if "code" in payload and payload["code"] is not None:
            tokens.append(f"reason={sanitize_upper_code(payload['code'])}")
        data = payload.get("data")
        if isinstance(data, Mapping):
            if "state" in data and data["state"] is not None:
                tokens.append(f"state={sanitize_lower_token(data['state'])}")
            if "stage" in data and data["stage"] is not None:
                tokens.append(f"stage={sanitize_lower_token(data['stage'])}")
            if "identityCommitted" in data and data["identityCommitted"] is not None:
                tokens.append(f"identity-committed={sanitize_bool_token(data['identityCommitted'])}")
            failure = data.get("failure")
            if isinstance(failure, Mapping) and "code" in failure and failure["code"] is not None:
                tokens.append(f"failure={sanitize_upper_code(failure['code'])}")
                if failure["code"] == OrgRegistryUnavailable.code:
                    reason = failure.get("registryReason")
                    if reason is not None:
                        value = reason if isinstance(reason, str) and reason in OrgRegistryUnavailable.reasons else REDACTED
                        tokens.append(f"registry-reason={value}")
                    status = failure.get("registryHttpStatus")
                    if status is not None:
                        tokens.append(f"registry-http-status={sanitize_http_status(status)}")
            error_data = data.get("errorData")
            if isinstance(error_data, Mapping):
                if "status" in error_data and error_data["status"] is not None:
                    tokens.append(f"issuer-status={sanitize_http_status(error_data['status'])}")
                if "error" in error_data and error_data["error"] is not None:
                    tokens.append(f"issuer-error={sanitize_oauth_error(error_data['error'])}")

    if isinstance(returncode, int) and not isinstance(returncode, bool):
        tokens.append(f"cli-exit={returncode}")
    tokens.append(f"output={output_kind}")
    tokens.append(format_login_timeout_detail(challenge_seen=challenge_seen, approval_done=approval_done))
    return " ".join(tokens)


def format_approval_failure_detail(status: object, payload: Mapping[str, Any] | None) -> str:
    """Format redacted http-status and issuer-code tokens for BetterAuth approval failures."""

    status_token = sanitize_http_status(status)
    if not isinstance(payload, Mapping) or "code" not in payload or payload["code"] is None:
        code_token = "absent"
    else:
        code_token = sanitize_upper_code(payload["code"])
    return f"http-status={status_token} issuer-code={code_token}"


def is_edge_challenge(headers: Any) -> bool:
    """Return True when HTTP response headers carry cf-mitigated: challenge."""

    if headers is None:
        return False
    if hasattr(headers, "get_all"):
        values = headers.get_all("cf-mitigated") or ()
        return any(isinstance(val, str) and val.strip().lower() == "challenge" for val in values)
    if isinstance(headers, Mapping):
        return any(
            isinstance(key, str)
            and key.lower() == "cf-mitigated"
            and isinstance(val, str)
            and val.strip().lower() == "challenge"
            for key, val in headers.items()
        )
    return False


def format_edge_challenge_detail(status: object) -> str:
    """Format redacted http-status detail for an edge challenge response."""

    return f"http-status={sanitize_http_status(status)}"


def is_login_registry_unavailable(stdout: str | None) -> bool:
    """Return True only when mobe login JSON carries the safe ORG_REGISTRY_UNAVAILABLE code."""

    _, payload = _parse_json_object(stdout)
    if payload is None:
        return False
    if payload.get("code") == "ORG_REGISTRY_UNAVAILABLE":
        return True
    data = payload.get("data")
    if isinstance(data, Mapping):
        failure = data.get("failure")
        if isinstance(failure, Mapping) and failure.get("code") == "ORG_REGISTRY_UNAVAILABLE":
            return True
    return False


def reap_bootstrap_daemon(daemon: Any) -> None:
    """Reap any runner-started ownerless bootstrap daemon process attached to daemon."""

    proc = getattr(daemon, "_e2e_bootstrap_proc", None)
    if proc is None:
        return
    daemon._e2e_bootstrap_proc = None
    if proc.poll() is None:
        for action in (
            lambda: proc.wait(timeout=5),
            lambda: (proc.terminate(), proc.wait(timeout=3)),
            lambda: (proc.kill(), proc.wait(timeout=3)),
        ):
            try:
                action()
                return
            except (OSError, subprocess.TimeoutExpired):
                continue


def start_bootstrap_daemon_for_login(
    daemon: Any,
    *,
    failure_cls: type[Exception],
    timeout: float = 30.0,
) -> Any:
    """Launch an isolated ownerless bootstrap daemon with pinned forwarding env before login."""

    state_dir = daemon.root / "state"
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [str(daemon.executable), "daemon", "run", "--json"],
        env=daemon.env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    daemon._e2e_bootstrap_proc = proc
    deadline = time.monotonic() + timeout
    socket_path = state_dir / "daemon.sock"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            reap_bootstrap_daemon(daemon)
            raise failure_cls(
                "isolated bootstrap daemon exited before login",
                step="login",
                item="bootstrap.start",
                code="BOOTSTRAP_START_FAILED",
            )
        try:
            probe = daemon_request_once("ping", {}, socket_path=socket_path, timeout=1.0)
        except Exception:
            time.sleep(0.1)
            continue
        if isinstance(probe, Mapping) and probe.get("phase") == "bootstrap":
            return proc
        time.sleep(0.1)
    reap_bootstrap_daemon(daemon)
    raise failure_cls(
        "isolated bootstrap daemon did not reach bootstrap phase",
        step="login",
        item="bootstrap.timeout",
        code="BOOTSTRAP_START_TIMEOUT",
    )
