# Decision record (F2 frozen C2 BetterAuth org-registry client, 2026-12-14):
# - Implements read and control requests against the frozen C2 BetterAuth
#   organization registry routes (/api/auth/mobe/org-registry/orgs,
#   /orgs/default, /orgs/:orgId/join-address, /orgs/:orgId/members/remove,
#   /orgs/:orgId/delete) using only stdlib urllib via default_http_request.
# - Obtains independent opaque mobe access tokens via OAuth2 device flow so
#   runner registry checks never touch or rotate any isolated daemon home's
#   secrets/login.json refresh token.
# - Enforces strict allowlist redaction: never logs or returns raw tokens,
#   emails, UUIDs, joinAddress strings, or raw server error text (such as
#   database messages); fails closed with REGISTRY_API_FAILED and allowlisted
#   http-status= / issuer-code= tokens on unexpected 5xx or malformed answers.
"""Frozen C2 BetterAuth organization registry client and cross-account controls."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _org_network_membership_auth import (  # noqa: E402
    HttpRequestFn,
    ScenarioFailure,
    StagingAccount,
    approve_device_code,
    default_http_request,
)
from _org_network_membership_login_reason import (  # noqa: E402
    format_approval_failure_detail,
)
from mobe.core.domain.cells.kinds.org.interface import CLIENT_AUDIENCE  # noqa: E402

REGISTRY_BASE_PATH = "/api/auth/mobe/org-registry"
TOKEN_POLL_TIMEOUT_SECONDS = 30.0


def _bearer_headers(issuer: str, token: str, *, json_body: bool = False) -> dict[str, str]:
    headers = {
        "accept": "application/json",
        "origin": issuer,
        "authorization": f"Bearer {token}",
    }
    if json_body:
        headers["content-type"] = "application/json"
    return headers


def _registry_call(
    issuer: str,
    token: str,
    path: str,
    *,
    method: str = "GET",
    payload: Mapping[str, Any] | None = None,
    http_request: HttpRequestFn = default_http_request,
) -> tuple[int, dict[str, Any]]:
    body: bytes | None = None
    has_body = payload is not None
    if payload is not None:
        body = json.dumps(dict(payload), separators=(",", ":")).encode("utf-8")
    status, data, _cookies = http_request(
        issuer + REGISTRY_BASE_PATH + path,
        method=method,
        headers=_bearer_headers(issuer, token, json_body=has_body),
        body=body,
    )
    return status, data


def mint_mobe_access_token(
    issuer: str,
    account: StagingAccount,
    *,
    account_index: int,
    http_request: HttpRequestFn = default_http_request,
    approve_fn: Callable[..., None] = approve_device_code,
    protected: set[str] | None = None,
) -> str:
    """Obtain an independent opaque mobe access token via staging OAuth2 device flow."""

    form_headers = {
        "accept": "application/json",
        "origin": issuer,
        "content-type": "application/x-www-form-urlencoded",
    }
    code_body = urlencode({"client_id": CLIENT_AUDIENCE}).encode("utf-8")
    status, challenge, _cookies = http_request(
        issuer + "/api/auth/device/code",
        method="POST",
        headers=form_headers,
        body=code_body,
    )
    device_code = challenge.get("device_code")
    user_code = challenge.get("user_code")
    if isinstance(device_code, str) and device_code and protected is not None:
        protected.add(device_code)
    if isinstance(user_code, str) and user_code and protected is not None:
        protected.add(user_code)
    if not (200 <= status < 300) or not isinstance(device_code, str) or not isinstance(user_code, str):
        raise ScenarioFailure(
            f"accounts[{account_index}] device code request failed",
            step="registry-auth",
            item=f"accounts[{account_index}].device-code",
            code="REGISTRY_AUTH_FAILED",
            detail=format_approval_failure_detail(status, challenge),
        )
    approve_fn(
        issuer,
        account,
        user_code,
        account_index=account_index,
        http_request=http_request,
    )
    token_body = urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": device_code,
            "client_id": CLIENT_AUDIENCE,
        }
    ).encode("utf-8")
    deadline = time.monotonic() + TOKEN_POLL_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        t_status, tok_resp, _cookies = http_request(
            issuer + "/api/auth/oauth2/token",
            method="POST",
            headers=form_headers,
            body=token_body,
        )
        access_token = tok_resp.get("access_token")
        refresh_token = tok_resp.get("refresh_token")
        if isinstance(refresh_token, str) and refresh_token and protected is not None:
            protected.add(refresh_token)
        if 200 <= t_status < 300 and isinstance(access_token, str) and access_token:
            if protected is not None:
                protected.add(access_token)
            return access_token
        if tok_resp.get("error") in ("authorization_pending", "slow_down"):
            time.sleep(0.5)
            continue
        raise ScenarioFailure(
            f"accounts[{account_index}] device token exchange failed",
            step="registry-auth",
            item=f"accounts[{account_index}].token",
            code="REGISTRY_AUTH_FAILED",
            detail=format_approval_failure_detail(t_status, tok_resp),
        )
    raise ScenarioFailure(
        f"accounts[{account_index}] device token exchange timed out",
        step="registry-auth",
        item=f"accounts[{account_index}].token",
        code="REGISTRY_AUTH_TIMEOUT",
    )


def registry_list_orgs(
    issuer: str,
    token: str,
    *,
    http_request: HttpRequestFn = default_http_request,
    step: str = "registry",
    item: str = "org-registry.list",
) -> list[dict[str, Any]]:
    """Call GET /api/auth/mobe/org-registry/orgs and return validated org rows."""

    status, data = _registry_call(issuer, token, "/orgs", method="GET", http_request=http_request)
    if status != 200 or not isinstance(data.get("orgs"), list):
        raise ScenarioFailure(
            "staging org-registry list failed",
            step=step,
            item=item,
            code="REGISTRY_API_FAILED",
            detail=format_approval_failure_detail(status, data),
        )
    rows: list[dict[str, Any]] = []
    for entry in data["orgs"]:
        if isinstance(entry, dict):
            rows.append(entry)
    return rows


def registry_get_default(
    issuer: str,
    token: str,
    *,
    http_request: HttpRequestFn = default_http_request,
    step: str = "registry",
    item: str = "org-registry.default",
) -> tuple[int, dict[str, Any] | None]:
    """Call GET /api/auth/mobe/org-registry/orgs/default; return (200, org) or (404, None)."""

    status, data = _registry_call(issuer, token, "/orgs/default", method="GET", http_request=http_request)
    if status == 404:
        return 404, None
    if status == 200 and isinstance(data.get("org"), dict):
        return 200, data["org"]
    raise ScenarioFailure(
        "staging org-registry default lookup failed",
        step=step,
        item=item,
        code="REGISTRY_API_FAILED",
        detail=format_approval_failure_detail(status, data),
    )


def registry_get_join_address(
    issuer: str,
    token: str,
    org_id: str,
    *,
    http_request: HttpRequestFn = default_http_request,
) -> tuple[int, dict[str, Any]]:
    """Call GET /api/auth/mobe/org-registry/orgs/:orgId/join-address."""

    return _registry_call(
        issuer,
        token,
        f"/orgs/{org_id}/join-address",
        method="GET",
        http_request=http_request,
    )


def registry_set_join_address(
    issuer: str,
    token: str,
    org_id: str,
    join_address: str | None,
    *,
    http_request: HttpRequestFn = default_http_request,
) -> tuple[int, dict[str, Any]]:
    """Call POST /api/auth/mobe/org-registry/orgs/:orgId/join-address."""

    return _registry_call(
        issuer,
        token,
        f"/orgs/{org_id}/join-address",
        method="POST",
        payload={"joinAddress": join_address},
        http_request=http_request,
    )


def registry_remove_member(
    issuer: str,
    token: str,
    org_id: str,
    member_uid: str,
    *,
    http_request: HttpRequestFn = default_http_request,
) -> tuple[int, dict[str, Any]]:
    """Call POST /api/auth/mobe/org-registry/orgs/:orgId/members/remove."""

    return _registry_call(
        issuer,
        token,
        f"/orgs/{org_id}/members/remove",
        method="POST",
        payload={"memberUid": member_uid},
        http_request=http_request,
    )


def registry_delete_org(
    issuer: str,
    token: str,
    org_id: str,
    *,
    http_request: HttpRequestFn = default_http_request,
) -> tuple[int, dict[str, Any]]:
    """Call POST /api/auth/mobe/org-registry/orgs/:orgId/delete."""

    return _registry_call(
        issuer,
        token,
        f"/orgs/{org_id}/delete",
        method="POST",
        payload={},
        http_request=http_request,
    )


def assert_cross_account_registry_controls(
    issuer: str,
    *,
    u1_token: str,
    u2_token: str,
    u3_token: str,
    u1_default_id: str | None,
    group_id: str,
    group_address: str,
    u2_uid: str,
    http_request: HttpRequestFn = default_http_request,
    step: str = "step3-cross-account-registry",
) -> dict[str, bool]:
    """Verify U3 cannot read U1's default org, write U1's joinAddress, or delete (G, U2)."""

    u3_def_status, u3_def_org = registry_get_default(
        issuer,
        u3_token,
        http_request=http_request,
        step=step,
        item="u3.default-isolation",
    )
    if u1_default_id and u3_def_status == 200 and isinstance(u3_def_org, Mapping):
        if u3_def_org.get("id") == u1_default_id:
            raise ScenarioFailure(
                "U3 default lookup leaked U1 default organization",
                step=step,
                item="u3.default-isolation",
                code="CROSS_ACCOUNT_DEFAULT_LEAK",
            )

    write_status, _write_body = registry_set_join_address(
        issuer,
        u3_token,
        group_id,
        None,
        http_request=http_request,
    )
    if write_status not in (403, 404):
        raise ScenarioFailure(
            "U3 foreign join-address write was not rejected",
            step=step,
            item="u3.join-address-write",
            code="CROSS_ACCOUNT_WRITE_ALLOWED",
            detail=f"http-status={write_status}",
        )

    rm_status, _rm_body = registry_remove_member(
        issuer,
        u3_token,
        group_id,
        u2_uid,
        http_request=http_request,
    )
    if rm_status not in (403, 404):
        raise ScenarioFailure(
            "U3 foreign member removal was not rejected",
            step=step,
            item="u3.member-remove",
            code="CROSS_ACCOUNT_REMOVE_ALLOWED",
            detail=f"http-status={rm_status}",
        )

    addr_status, addr_body = registry_get_join_address(
        issuer,
        u1_token,
        group_id,
        http_request=http_request,
    )
    if addr_status != 200 or addr_body.get("joinAddress") != group_address:
        raise ScenarioFailure(
            "U1 group joinAddress did not remain intact after foreign write attempt",
            step=step,
            item="u1.join-address-intact",
            code="GROUP_ADDRESS_MUTATED",
        )

    u2_rows = registry_list_orgs(
        issuer,
        u2_token,
        http_request=http_request,
        step=step,
        item="u2.membership-intact",
    )
    if not any(row.get("id") == group_id for row in u2_rows):
        raise ScenarioFailure(
            "U2 group membership row disappeared after foreign remove attempt",
            step=step,
            item="u2.membership-intact",
            code="MEMBER_ROW_MUTATED",
        )

    return {
        "u3DefaultIsolated": True,
        "u3JoinAddressWriteRejected": True,
        "u3MemberRemoveRejected": True,
        "u1GroupAddressIntact": True,
        "u2MembershipIntact": True,
    }
