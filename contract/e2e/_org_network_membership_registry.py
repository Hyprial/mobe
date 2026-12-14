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
    RegistryFatalFailure,
    ScenarioFailure,
    SegmentVerdict,
    StagingAccount,
    TeardownOutcomeUnknown,
    approve_device_code,
    default_http_request,
    read_membership_store,
)
from _org_network_membership_login_reason import (  # noqa: E402
    format_approval_failure_detail,
    sanitize_upper_code,
)
from _org_network_membership_probes import (  # noqa: E402
    cleanup_org_on_authority,
    daemon_request,
    is_confirmed_delete_result,
    is_daemon_registry_fatal,
    raise_if_daemon_registry_fatal,
)
from _org_network_membership_topology import is_canonical_uuid4  # noqa: E402
from mobe.core.domain.cells.kinds.org.interface import CLIENT_AUDIENCE  # noqa: E402

REGISTRY_BASE_PATH = "/api/auth/mobe/org-registry"
TOKEN_POLL_TIMEOUT_SECONDS = 30.0


def _contains_missing_table_indicator(value: Any) -> bool:
    if isinstance(value, str):
        lowered = value.lower()
        return (
            "no such table" in lowered
            or ("relation" in lowered and "does not exist" in lowered)
            or "missing_table" in lowered
            or "table_missing" in lowered
        )
    if isinstance(value, Mapping):
        return any(_contains_missing_table_indicator(v) for v in value.values())
    if isinstance(value, list):
        return any(_contains_missing_table_indicator(v) for v in value)
    return False


def is_registry_fatal_response(status: int, data: Mapping[str, Any]) -> bool:
    """Return True on HTTP 5xx or missing-table registry responses without exposing body text."""

    return (500 <= status <= 599) or _contains_missing_table_indicator(data)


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
    http_request: HttpRequestFn | None = None,
    step: str = "registry",
    item: str = "org-registry",
) -> tuple[int, dict[str, Any]]:
    call_http = http_request or default_http_request
    body: bytes | None = None
    has_body = payload is not None
    if payload is not None:
        body = json.dumps(dict(payload), separators=(",", ":")).encode("utf-8")
    status, data, _cookies = call_http(
        issuer + REGISTRY_BASE_PATH + path,
        method=method,
        headers=_bearer_headers(issuer, token, json_body=has_body),
        body=body,
    )
    if is_registry_fatal_response(status, data):
        raise RegistryFatalFailure(
            "staging org-registry returned fatal server or schema error",
            step=step,
            item=item,
            code="REGISTRY_API_FAILED",
            detail=format_approval_failure_detail(status, data),
        )
    return status, data


def mint_mobe_access_token(
    issuer: str,
    account: StagingAccount,
    *,
    account_index: int,
    http_request: HttpRequestFn | None = None,
    approve_fn: Callable[..., None] = approve_device_code,
    protected: set[str] | None = None,
) -> str:
    """Obtain an independent opaque mobe access token via staging OAuth2 device flow."""

    call_http = http_request or default_http_request
    form_headers = {
        "accept": "application/json",
        "origin": issuer,
        "content-type": "application/x-www-form-urlencoded",
    }
    code_body = urlencode({"client_id": CLIENT_AUDIENCE}).encode("utf-8")
    status, challenge, _cookies = call_http(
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
        http_request=call_http,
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
        t_status, tok_resp, _cookies = call_http(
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
    http_request: HttpRequestFn | None = None,
    step: str = "registry",
    item: str = "org-registry.list",
) -> list[dict[str, Any]]:
    """Call GET /api/auth/mobe/org-registry/orgs and return validated org rows."""

    status, data = _registry_call(
        issuer, token, "/orgs", method="GET", http_request=http_request, step=step, item=item,
    )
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


def parse_default_read_uuid(
    status: int,
    row: Any,
    *,
    step: str,
    item: str,
    protected: set[str],
) -> str | None:
    """Validate a default-org lookup result; only 404 means absent, malformed 200 raises."""

    if status == 404 and row is None:
        return None
    if status == 200:
        if isinstance(row, Mapping):
            raw_id = row.get("id")
            if isinstance(raw_id, str) and raw_id:
                protected.add(raw_id)
            if is_canonical_uuid4(raw_id):
                assert isinstance(raw_id, str)
                return raw_id
        raise ScenarioFailure(
            "default org lookup returned malformed 200 payload",
            step=step,
            item=item,
            code="REGISTRY_RESPONSE_INVALID",
        )
    raise ScenarioFailure(
        "default org lookup returned unexpected status",
        step=step,
        item=item,
        code="REGISTRY_API_FAILED",
    )


def registry_get_default(
    issuer: str,
    token: str,
    *,
    http_request: HttpRequestFn | None = None,
    step: str = "registry",
    item: str = "org-registry.default",
) -> tuple[int, dict[str, Any] | None]:
    """Call GET /api/auth/mobe/org-registry/orgs/default; return (200, org) or (404, None)."""

    status, data = _registry_call(
        issuer, token, "/orgs/default", method="GET", http_request=http_request, step=step, item=item,
    )
    if status == 404:
        return 404, None
    if status == 200:
        org = data.get("org")
        if isinstance(org, dict) and is_canonical_uuid4(org.get("id")):
            return 200, org
        raise ScenarioFailure(
            "staging org-registry default lookup returned malformed org payload",
            step=step,
            item=item,
            code="REGISTRY_RESPONSE_INVALID",
            detail=format_approval_failure_detail(status, data),
        )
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
    http_request: HttpRequestFn | None = None,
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
    http_request: HttpRequestFn | None = None,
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
    http_request: HttpRequestFn | None = None,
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
    http_request: HttpRequestFn | None = None,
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
    http_request: HttpRequestFn | None = None,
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


def _daemon_is_local_authority(daemon: Any, space_id: str) -> bool:
    if not is_canonical_uuid4(space_id):
        return False
    store = read_membership_store(daemon.root / "home")
    tailnets = store.get("tailnets")
    if not isinstance(tailnets, dict):
        return False
    row = tailnets.get(space_id)
    if not isinstance(row, Mapping) or row.get("closed") is True:
        return False
    if row.get("role") != "authority":
        return False
    tid = row.get("tailnetId")
    if tid is not None and tid != "" and tid != space_id:
        return False
    return True


def find_verified_default_authority(
    candidates: list[tuple[str, Any]],
    space_id: str,
    *,
    request_fn: Callable[..., dict[str, Any]] | None = None,
) -> tuple[str, Any, str] | None:
    """Identify the single local daemon owning authority for space_id and return (slot, daemon, org_name)."""

    if not is_canonical_uuid4(space_id):
        return None
    call = request_fn or daemon_request
    matches: list[tuple[str, Any, str]] = []
    for slot, daemon in candidates:
        if not _daemon_is_local_authority(daemon, space_id):
            continue
        try:
            resp = call(daemon, "org.list", {})
        except Exception:
            continue
        rows = resp.get("orgs") if isinstance(resp, Mapping) else None
        if not isinstance(rows, list):
            continue
        matching_rows = [
            row for row in rows
            if isinstance(row, Mapping) and row.get("spaceId") == space_id
        ]
        if len(matching_rows) != 1:
            continue
        org_row = matching_rows[0]
        if org_row.get("parent"):
            continue
        row_tid = org_row.get("tailnetId")
        if row_tid is not None and row_tid != "" and row_tid != space_id:
            continue
        org_name = str(org_row.get("org") or org_row.get("name") or "")
        if org_name:
            matches.append((slot, daemon, org_name))
    if len(matches) != 1:
        return None
    return matches[0]


def confirmed_delete_on_authority(
    authority: Any,
    org_name: str,
    *,
    step: str,
    item: str,
    request_fn: Callable[..., dict[str, Any]] | None = None,
) -> None:
    """Run ordinary confirmed org.delete on the verified local authority daemon."""

    call = request_fn or daemon_request
    try:
        call(authority, "org.request_policy.set", {"org": org_name, "accept": False}, timeout=15.0)
    except Exception as error:
        raise_if_daemon_registry_fatal(error, step=step, item=item, method="org.request_policy.set", in_teardown=True)
    try:
        preview = call(authority, "org.delete", {"org": org_name}, timeout=15.0)
    except Exception as error:
        raise_if_daemon_registry_fatal(error, step=step, item=item, method="org.delete", in_teardown=True)
        raise ScenarioFailure(
            "default org delete preview failed on verified authority",
            step=step,
            item=item,
            code=getattr(error, "code", None) or "DEFAULT_CLEANUP_FAILED",
        ) from None
    op_id = preview.get("operationId") if isinstance(preview, Mapping) else None
    if not isinstance(preview, Mapping) or preview.get("ok") is False or not isinstance(op_id, str) or not op_id:
        raise ScenarioFailure(
            "default org delete preview returned no operationId",
            step=step,
            item=item,
            code="DEFAULT_CLEANUP_FAILED",
        )
    try:
        result = call(
            authority,
            "org.delete",
            {"org": org_name, "confirmed": True, "operationId": op_id},
            timeout=30.0,
        )
    except Exception as error:
        raise_if_daemon_registry_fatal(error, step=step, item=item, method="org.delete", in_teardown=True)
        raise TeardownOutcomeUnknown(
            "confirmed default org.delete did not establish its outcome",
            step=step,
            item=item,
            code="TEARDOWN_OUTCOME_UNKNOWN",
        ) from None
    if not is_confirmed_delete_result(result, expected_operation_id=op_id):
        raise TeardownOutcomeUnknown(
            "confirmed default org.delete did not return a confirmed completion result",
            step=step,
            item=item,
            code="TEARDOWN_OUTCOME_UNKNOWN",
        )


class RunDefaultTracker:
    """Tracks pre-existing vs run-created default org UUIDs across segments to prevent orphaning."""

    def __init__(self) -> None:
        self._preexisting: dict[int, str | None] = {}
        self._tokens: dict[int, str] = {}
        self._fatal_error: BaseException | None = None

    @property
    def fatal_triggered(self) -> bool:
        return self._fatal_error is not None

    def record_fatal(self, error: BaseException | None = None) -> None:
        if self._fatal_error is None:
            self._fatal_error = error if error is not None else RegistryFatalFailure(
                "staging org-registry unavailable",
                step="teardown",
                item="org-registry",
                code="REGISTRY_UNAVAILABLE",
            )

    def has_snapshot(self, account_index: int) -> bool:
        return account_index in self._preexisting

    def preexisting_id(self, account_index: int) -> str | None:
        return self._preexisting.get(account_index)

    def record_preexisting(self, account_index: int, default_id: str | None) -> None:
        if account_index not in self._preexisting:
            self._preexisting[account_index] = default_id

    def token_for(
        self,
        issuer: str,
        account: StagingAccount,
        *,
        protected: set[str],
        mint_fn: Callable[..., str] | None = None,
    ) -> str:
        cached = self._tokens.get(account.index)
        if cached:
            return cached
        mint = mint_fn or mint_mobe_access_token
        tok = mint(issuer, account, account_index=account.index, protected=protected)
        self._tokens[account.index] = tok
        return tok

    def ensure_account_before_login(
        self,
        issuer: str,
        account: StagingAccount,
        *,
        protected: set[str],
        step: str,
        mint_fn: Callable[..., str] | None = None,
        get_default_fn: Callable[..., tuple[int, dict[str, Any] | None]] | None = None,
    ) -> str | None:
        """Snapshot pre-existing default on first sight, or fail if a prior segment left an orphan."""

        if self._fatal_error is not None:
            raise self._fatal_error
        try:
            tok = self.token_for(issuer, account, protected=protected, mint_fn=mint_fn)
            get_def = get_default_fn or registry_get_default
            status, row = get_def(issuer, tok, step=step, item=f"accounts[{account.index}].default-org")
        except Exception as error:
            if is_daemon_registry_fatal(error):
                self.record_fatal(error)
            raise
        current_id = parse_default_read_uuid(
            status,
            row,
            step=step,
            item=f"accounts[{account.index}].default-org",
            protected=protected,
        )
        if not self.has_snapshot(account.index):
            self.record_preexisting(account.index, current_id)
            return current_id
        pre_id = self.preexisting_id(account.index)
        if pre_id is None and current_id is not None:
            raise ScenarioFailure(
                f"unexpected leftover default org before login for accounts[{account.index}]",
                step=step,
                item=f"accounts[{account.index}].default-org",
                code="DEFAULT_ORG_LEFTOVER",
            )
        return current_id

    def cleanup_run_created_default(
        self,
        issuer: str,
        account: StagingAccount,
        candidates: list[tuple[str, Any]],
        *,
        protected: set[str],
        step: str,
        mint_fn: Callable[..., str] | None = None,
        get_default_fn: Callable[..., tuple[int, dict[str, Any] | None]] | None = None,
        request_fn: Callable[..., dict[str, Any]] | None = None,
        expected_uuid: str | None = None,
    ) -> dict[str, Any]:
        """Delete only an exact UUID positively created by this run on its verified local authority."""

        if self._fatal_error is not None:
            return {"cleaned": False, "skippedAfterFatalRegistry": True}
        if not self.has_snapshot(account.index):
            return {"cleaned": False, "skippedNoPreloginSnapshot": True}
        pre_id = self.preexisting_id(account.index)
        try:
            tok = self.token_for(issuer, account, protected=protected, mint_fn=mint_fn)
            get_def = get_default_fn or registry_get_default
            status, row = get_def(issuer, tok, step=step, item=f"accounts[{account.index}].default-cleanup")
            current_id = parse_default_read_uuid(
                status,
                row,
                step=step,
                item=f"accounts[{account.index}].default-cleanup",
                protected=protected,
            )
            if current_id is None:
                return {"cleaned": False, "preexistingPreserved": pre_id is not None}
            if pre_id is not None:
                if current_id == pre_id:
                    return {"cleaned": False, "preexistingPreserved": True}
                raise ScenarioFailure(
                    f"active default org diverged from pre-existing default on accounts[{account.index}]",
                    step=step,
                    item=f"accounts[{account.index}].default-cleanup",
                    code="DEFAULT_ORG_CHANGED",
                )
            if expected_uuid is not None and current_id != expected_uuid:
                raise ScenarioFailure(
                    "active default org UUID did not match run-created UUID",
                    step=step,
                    item=f"accounts[{account.index}].default-cleanup",
                    code="DEFAULT_ORG_LEFTOVER",
                )
            found = find_verified_default_authority(candidates, current_id, request_fn=request_fn)
            if found is None:
                raise ScenarioFailure(
                    f"no single verified local authority found for run-created default org on accounts[{account.index}]",
                    step=step,
                    item=f"accounts[{account.index}].default-authority",
                    code="DEFAULT_AUTHORITY_UNAVAILABLE",
                )
            slot, authority, org_name = found
            confirmed_delete_on_authority(
                authority,
                org_name,
                step=step,
                item=f"accounts[{account.index}].default-delete",
                request_fn=request_fn,
            )
            post_status, post_row = get_def(issuer, tok, step=step, item=f"accounts[{account.index}].default-verify")
            post_id = parse_default_read_uuid(
                post_status,
                post_row,
                step=step,
                item=f"accounts[{account.index}].default-verify",
                protected=protected,
            )
            if post_id is not None:
                raise ScenarioFailure(
                    f"run-created default org remained active after confirmed delete for accounts[{account.index}]",
                    step=step,
                    item=f"accounts[{account.index}].default-verify",
                    code="DEFAULT_ORG_LEFTOVER",
                )
            return {"cleaned": True, "authoritySlot": slot, "preexistingPreserved": False}
        except Exception as error:
            if is_daemon_registry_fatal(error):
                self.record_fatal(error)
            raise


def cleanup_segment_defaults(
    tracker: RunDefaultTracker | None,
    config: Any,
    account_groups: tuple[tuple[int, list[tuple[str, Any]]], ...],
    *,
    protected: set[str],
    step: str,
    mint_fn: Callable[..., str] | None = None,
    get_default_fn: Callable[..., tuple[int, dict[str, Any] | None]] | None = None,
    request_fn: Callable[..., dict[str, Any]] | None = None,
    best_effort: bool = False,
) -> dict[str, Any]:
    """Clean up run-created default orgs across a segment's accounts without touching pre-existing ones."""

    if tracker is None or tracker.fatal_triggered:
        return {}
    out: dict[str, Any] = {}
    for acc_idx, cands in account_groups:
        if tracker.fatal_triggered:
            break
        try:
            out[f"account{acc_idx}"] = tracker.cleanup_run_created_default(
                config.staging_issuer,
                config.accounts[acc_idx],
                cands,
                protected=protected,
                step=step,
                mint_fn=mint_fn,
                get_default_fn=get_default_fn,
                request_fn=request_fn,
            )
        except Exception as error:
            if is_daemon_registry_fatal(error):
                tracker.record_fatal(error)
                raise
            if not best_effort:
                raise
    return out


def _promote_teardown_fatal(
    verdict: SegmentVerdict,
    evidence: dict[str, Any],
    fatal_err: BaseException,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    stop_reason = str(getattr(fatal_err, "stop_reason", "registry_unavailable") or "registry_unavailable")
    default_code = (
        "TEARDOWN_OUTCOME_UNKNOWN"
        if stop_reason == "teardown_outcome_unknown"
        else ("REGISTRY_OUTCOME_UNKNOWN" if stop_reason == "registry_outcome_unknown" else "REGISTRY_API_FAILED")
    )
    fatal_code = sanitize_upper_code(getattr(fatal_err, "code", None)) or default_code
    evidence["stopRun"] = True
    evidence["stopReason"] = stop_reason
    evidence["cleanupIncomplete"] = True
    if stop_reason in ("teardown_outcome_unknown", "registry_outcome_unknown"):
        evidence["teardownOutcomeUnknown"] = True
        evidence["teardownStopCode"] = fatal_code
    else:
        evidence["teardownFatalCode"] = fatal_code
    evidence["verdict"] = "FAIL"
    extra = dict(verdict.extra)
    extra["stopRun"] = True
    extra["stopReason"] = stop_reason
    if verdict.status == "FAIL":
        return (
            SegmentVerdict(
                segment=verdict.segment, status="FAIL", step=verdict.step, item=verdict.item,
                code=verdict.code, detail=verdict.detail, elapsed_seconds=verdict.elapsed_seconds, extra=extra,
            ),
            evidence,
        )
    return (
        SegmentVerdict(
            segment=verdict.segment, status="FAIL",
            step=str(getattr(fatal_err, "step", "teardown") or "teardown"),
            item=str(getattr(fatal_err, "item", "teardown") or "teardown"),
            code=fatal_code, detail=str(getattr(fatal_err, "detail", "") or ""),
            elapsed_seconds=verdict.elapsed_seconds, extra=extra,
        ),
        evidence,
    )


def finalize_segment_teardown(
    verdict: SegmentVerdict,
    evidence: dict[str, Any],
    *,
    tracker: RunDefaultTracker | None,
    config: Any,
    protected: set[str],
    step: str,
    cleanup_orgs: tuple[tuple[Any, str], ...] = (),
    default_groups: tuple[tuple[int, list[tuple[str, Any]]], ...] = (),
    defaults_cleaned: bool = False,
    expected_uuid: str | None = None,
    cleanup_org_fn: Callable[[Any, str], None] | None = None,
    mint_fn: Callable[..., str] | None = None,
    get_default_fn: Callable[..., tuple[int, dict[str, Any] | None]] | None = None,
    request_fn: Callable[..., dict[str, Any]] | None = None,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    """Run registry-touching teardown unless a stop-run failure already fired, stopping on first stop-run error."""

    already_fatal = (
        verdict.extra.get("stopRun") is True
        or evidence.get("stopRun") is True
        or (tracker is not None and tracker.fatal_triggered)
    )
    if already_fatal:
        existing_reason = str(verdict.extra.get("stopReason") or evidence.get("stopReason") or "registry_unavailable")
        if tracker is not None:
            tracker.record_fatal()
        has_pending_cleanup = bool(cleanup_orgs) or (not defaults_cleaned and bool(default_groups))
        if has_pending_cleanup:
            evidence["cleanupIncomplete"] = True
            if existing_reason in ("teardown_outcome_unknown", "registry_outcome_unknown"):
                evidence["teardownSkippedAfterUnknownOutcome"] = True
            else:
                evidence["teardownSkippedAfterFatalRegistry"] = True
        evidence["stopRun"] = True
        evidence["stopReason"] = existing_reason
        if verdict.extra.get("stopRun") is not True:
            extra = dict(verdict.extra)
            extra["stopRun"] = True
            extra["stopReason"] = existing_reason
            verdict = SegmentVerdict(
                segment=verdict.segment, status=verdict.status, step=verdict.step, item=verdict.item,
                code=verdict.code, detail=verdict.detail, elapsed_seconds=verdict.elapsed_seconds, extra=extra,
            )
        return verdict, evidence

    for auth_daemon, org_name in cleanup_orgs:
        try:
            if cleanup_org_fn is None:
                cleanup_org_on_authority(auth_daemon, org_name, step=step, best_effort=True, request_fn=request_fn)
            else:
                cleanup_org_fn(auth_daemon, org_name)
        except Exception as error:
            if is_daemon_registry_fatal(error):
                if tracker is not None:
                    tracker.record_fatal(error)
                return _promote_teardown_fatal(verdict, evidence, error)

    if not defaults_cleaned and default_groups and tracker is not None:
        try:
            if expected_uuid is not None and len(default_groups) == 1:
                acc_idx, cands = default_groups[0]
                tracker.cleanup_run_created_default(
                    config.staging_issuer,
                    config.accounts[acc_idx],
                    cands,
                    protected=protected,
                    step=step,
                    mint_fn=mint_fn,
                    get_default_fn=get_default_fn,
                    request_fn=request_fn,
                    expected_uuid=expected_uuid,
                )
            else:
                cleanup_segment_defaults(
                    tracker,
                    config,
                    default_groups,
                    protected=protected,
                    step=step,
                    mint_fn=mint_fn,
                    get_default_fn=get_default_fn,
                    request_fn=request_fn,
                    best_effort=True,
                )
        except Exception as error:
            if is_daemon_registry_fatal(error):
                tracker.record_fatal(error)
                return _promote_teardown_fatal(verdict, evidence, error)
    return verdict, evidence
