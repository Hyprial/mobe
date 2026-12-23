"""BetterAuth device approval and bounded HTTP throttling for E2E-034."""

from __future__ import annotations

import json
import ssl
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _org_network_membership_login_reason import (  # noqa: E402
    format_approval_failure_detail,
    format_edge_challenge_detail,
    is_edge_challenge,
)

HTTP_TIMEOUT_SECONDS = 15.0
RATE_LIMIT_RETRY_BUDGET_SECONDS = 60
_RATE_LIMITED_IDENTITY_PATHS = frozenset({
    "/api/auth/sign-in/email", "/api/auth/get-session", "/api/auth/device",
    "/api/auth/device/approve", "/api/auth/device/code",
})


class ScenarioFailure(AssertionError):
    """A scenario failure with structured, secret-free step/item metadata."""

    def __init__(
        self,
        message: str,
        *,
        step: str = "execution",
        item: str = "check",
        code: str = "FAILED",
        detail: str = "",
    ) -> None:
        super().__init__(message)
        self.step = step
        self.item = item
        self.code = code
        self.detail = detail


class PrerequisiteUnavailable(RuntimeError):
    """A missing or invalid staging prerequisite that produces BLOCKED."""

    def __init__(self, message: str, *, item: str = "") -> None:
        super().__init__(message)
        self.item = item


@dataclass(frozen=True, slots=True)
class StagingAccount:
    """One indexed staging account; never serialized into logs or evidence."""

    index: int
    email: str
    password: str
    username: str = ""

    def secret_literals(self) -> tuple[str, ...]:
        """Sensitive substrings that must never appear in outputs or artifacts."""

        values: list[str] = [self.email, self.password]
        local, _, domain = self.email.partition("@")
        if local:
            values.append(local)
        if domain:
            values.append(domain)
        if self.username:
            values.append(self.username)
        return tuple(item for item in values if item)


HttpRequestFn = Callable[
    ...,
    tuple[int, dict[str, Any], list[str]],
]


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)


def controlled_issuer_opener(ca_file: Path) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=str(ca_file))),
        _NoRedirectHandler(),
    )


def default_http_request(
    url: str,
    *,
    method: str,
    headers: dict[str, str],
    body: bytes | None,
    opener: urllib.request.OpenerDirector | None = None,
) -> tuple[int, dict[str, Any], list[str]]:
    """Send JSON without redirects, waiting on explicit identity throttling only."""

    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    opener = opener or urllib.request.build_opener(_NoRedirectHandler())
    deadline = time.monotonic() + RATE_LIMIT_RETRY_BUDGET_SECONDS
    status, parsed, set_cookies, retry_after = _request_json_once(opener, req)
    if urlsplit(url).path in _RATE_LIMITED_IDENTITY_PATHS:
        for fallback in (2, 4, 8):
            if status != 429:
                break
            delay = max(1.0, retry_after if retry_after is not None else fallback)
            if time.monotonic() + delay >= deadline:
                break
            time.sleep(delay)
            status, parsed, set_cookies, retry_after = _request_json_once(opener, req)
    return status, parsed, set_cookies


def _retry_after_seconds(headers: Any) -> float | None:
    if headers is None:
        return None
    waits = []
    for name in ("Retry-After", "X-Retry-After"):
        value = headers.get(name)
        if not value:
            continue
        value = value.strip()
        if value.isascii() and value.isdecimal():
            waits.append(float(value))
            continue
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is not None:
                waits.append(date.timestamp() - time.time())
        except (ValueError, TypeError, OverflowError, OSError):
            continue
    return max(waits, default=None)


def _request_json_once(
    opener: Any, req: urllib.request.Request,
) -> tuple[int, dict[str, Any], list[str], float | None]:
    response_headers: Any = None
    try:
        with opener.open(req, timeout=HTTP_TIMEOUT_SECONDS) as response:
            status = int(response.status)
            raw = response.read().decode("utf-8", errors="replace")
            response_headers = response.headers
            set_cookies = list(response.headers.get_all("Set-Cookie") or []) if response.headers else []
    except urllib.error.HTTPError as error:
        status = int(error.code)
        raw = error.read().decode("utf-8", errors="replace")
        response_headers = error.headers
        set_cookies = list(error.headers.get_all("Set-Cookie") or []) if error.headers else []
    except (OSError, ValueError) as error:
        raise ScenarioFailure(
            "staging identity request failed",
            step="login",
            item="http",
            code="IDENTITY_HTTP_ERROR",
        ) from error
    if is_edge_challenge(response_headers):
        raise ScenarioFailure(
            "staging identity request blocked by edge challenge",
            step="login",
            item="http",
            code="STAGING_EDGE_CHALLENGE",
            detail=format_edge_challenge_detail(status),
        )
    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except ValueError:
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}
    return status, parsed, set_cookies, _retry_after_seconds(response_headers) if status == 429 else None


def _parse_set_cookie(cookies: dict[str, str], header_values: Iterable[str]) -> None:
    for header in header_values:
        pair = header.split(";", 1)[0].strip()
        if "=" in pair:
            name, _, _ = pair.partition("=")
            if name:
                cookies[name] = pair


def approve_device_code(
    issuer: str,
    account: StagingAccount | Mapping[str, Any],
    user_code: str,
    *,
    account_index: int,
    http_request: HttpRequestFn = default_http_request,
) -> None:
    """Approve one OIDC device user code via BetterAuth session endpoints."""

    email = account.email if isinstance(account, StagingAccount) else str(account.get("email", ""))
    password = account.password if isinstance(account, StagingAccount) else str(account.get("password", ""))
    cookies: dict[str, str] = {}

    def session_call(path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        headers: dict[str, str] = {"accept": "application/json", "origin": issuer}
        if cookies:
            headers["cookie"] = "; ".join(cookies.values())
        body: bytes | None = None
        method = "GET"
        if payload is not None:
            method = "POST"
            headers["content-type"] = "application/json"
            body = json.dumps(payload).encode("utf-8")
        status, data, set_cookies = http_request(
            issuer + path, method=method, headers=headers, body=body,
        )
        _parse_set_cookie(cookies, set_cookies)
        return status, data

    status, sign_in = session_call(
        "/api/auth/sign-in/email", {"email": email, "password": password},
    )
    if sign_in.get("code") == "EMAIL_NOT_VERIFIED":
        raise PrerequisiteUnavailable(f"accounts[{account_index}] email not verified")
    if not (200 <= status < 300) or not cookies:
        raise ScenarioFailure(
            f"accounts[{account_index}] staging sign-in failed",
            step="login",
            item=f"accounts[{account_index}].sign-in",
            code="STAGING_SIGN_IN_FAILED",
            detail=format_approval_failure_detail(status, sign_in),
        )

    sess_status, session = session_call("/api/auth/get-session")
    user = session.get("user") if isinstance(session.get("user"), dict) else {}
    if not (200 <= sess_status < 300) or user.get("email") != email:
        raise ScenarioFailure(
            f"accounts[{account_index}] staging session mismatch",
            step="login",
            item=f"accounts[{account_index}].session",
            code="STAGING_SESSION_MISMATCH",
            detail=format_approval_failure_detail(sess_status, session),
        )
    if user.get("emailVerified") is not True:
        raise PrerequisiteUnavailable(f"accounts[{account_index}] email not verified")

    query = urlencode({"user_code": user_code})
    dev_status, dev_response = session_call(f"/api/auth/device?{query}")
    if not (200 <= dev_status < 300):
        raise ScenarioFailure(
            f"accounts[{account_index}] device request lookup failed",
            step="login",
            item=f"accounts[{account_index}].device-lookup",
            code="STAGING_DEVICE_NOT_FOUND",
            detail=format_approval_failure_detail(dev_status, dev_response),
        )

    app_status, app_response = session_call("/api/auth/device/approve", {"userCode": user_code})
    if not (200 <= app_status < 300):
        raise ScenarioFailure(
            f"accounts[{account_index}] device approval failed",
            step="login",
            item=f"accounts[{account_index}].device-approve",
            code="STAGING_DEVICE_APPROVE_FAILED",
            detail=format_approval_failure_detail(app_status, app_response),
        )
