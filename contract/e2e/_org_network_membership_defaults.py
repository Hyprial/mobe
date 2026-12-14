# Decision record (E2E-034 exact creator-owned default cleanup, 2026-12-14):
# - Staging-only startup cleanup targets an exact canonical personal registry row
#   after same-account userinfo creator verification and a run-owned authority guard.
# - Run-created defaults require confirmed ordinary org.delete on the verified live
#   authority before the creator registry delete and absence confirmation.
# - Final verification is read-only. No SQL, credentials fixtures, workflow changes,
#   or cross-account admission changes are involved.
"""Creator-verified default-registry lifecycle for E2E-034."""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _org_network_membership_auth import (  # noqa: E402
    RegistryFatalFailure,
    ScenarioFailure,
    StagingAccount,
    TeardownOutcomeUnknown,
    default_http_request,
    read_membership_store,
)
from _org_network_membership_login_reason import format_approval_failure_detail  # noqa: E402
from _org_network_membership_probes import (  # noqa: E402
    ScenarioTimeout,
    daemon_request,
    is_confirmed_delete_result,
    is_daemon_registry_fatal,
    raise_if_daemon_registry_fatal,
)
from _org_network_membership_topology import is_canonical_uuid4  # noqa: E402
from mobe.kernel import is_user_id_segment  # noqa: E402


def mint_mobe_access_token(*args: Any, **kwargs: Any) -> str:
    from _org_network_membership_registry import mint_mobe_access_token as implementation

    return implementation(*args, **kwargs)


def registry_get_default(*args: Any, **kwargs: Any) -> tuple[int, dict[str, Any] | None]:
    from _org_network_membership_registry import registry_get_default as implementation

    return implementation(*args, **kwargs)


def registry_delete_org(*args: Any, **kwargs: Any) -> tuple[int, dict[str, Any]]:
    from _org_network_membership_registry import registry_delete_org as implementation

    return implementation(*args, **kwargs)


def parse_default_read_uuid(*args: Any, **kwargs: Any) -> str | None:
    from _org_network_membership_registry import parse_default_read_uuid as implementation

    return implementation(*args, **kwargs)


def _same_origin(endpoint: str, issuer: str) -> bool:
    try:
        parts = urlsplit(endpoint)
        if parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.password is not None or parts.query or parts.fragment:
            return False
        origin = f"{parts.scheme}://{parts.hostname}" + (f":{parts.port}" if parts.port is not None else "")
    except ValueError:
        return False
    return origin == issuer and parts.path not in ("", "/")


def verified_account_uid(
    issuer: str,
    account: StagingAccount,
    *,
    access_token: str,
    protected: set[str] | None = None,
    http_request: Callable[..., tuple[int, dict[str, Any], list[str]]] | None = None,
) -> str:
    """Resolve the immutable account UID through issuer discovery and userinfo."""

    call = http_request or default_http_request
    headers = {"accept": "application/json", "origin": issuer}
    status, discovery, _ = call(issuer + "/.well-known/openid-configuration", method="GET", headers=headers, body=None)
    endpoint = discovery.get("userinfo_endpoint")
    if status != 200 or discovery.get("issuer") != issuer or not isinstance(endpoint, str) or not _same_origin(endpoint, issuer):
        raise RegistryFatalFailure(
            f"accounts[{account.index}] userinfo discovery failed",
            step="registry-auth", item=f"accounts[{account.index}].userinfo",
            code="REGISTRY_AUTH_FAILED", detail=format_approval_failure_detail(status, discovery),
        )
    if protected is not None:
        protected.add(endpoint)
    status, claims, _ = call(
        endpoint, method="GET", headers={**headers, "authorization": f"Bearer {access_token}"}, body=None,
    )
    subject = claims.get("sub")
    if status != 200 or not isinstance(subject, str) or not is_user_id_segment(f"u.{subject}"):
        raise RegistryFatalFailure(
            f"accounts[{account.index}] userinfo UID verification failed",
            step="registry-auth", item=f"accounts[{account.index}].userinfo",
            code="REGISTRY_AUTH_FAILED", detail=format_approval_failure_detail(status, claims),
        )
    if protected is not None:
        protected.update((subject, f"u.{subject}"))
        for key in ("preferred_username", "email"):
            value = claims.get(key)
            if isinstance(value, str) and value:
                protected.add(value)
    return subject


def _tailnet_authority_device_id(row: Mapping[str, Any]) -> str | None:
    direct = row.get("authorityDeviceId")
    nested = row.get("authority")
    nested_id = nested.get("deviceId") if isinstance(nested, Mapping) else None
    if direct is not None and nested_id is not None and direct != nested_id:
        return None
    value = direct if direct is not None else nested_id
    return value if isinstance(value, str) and value else None


def _daemon_is_local_authority(daemon: Any, space_id: str) -> bool:
    if not is_canonical_uuid4(space_id):
        return False
    store = read_membership_store(daemon.root / "home")
    tailnets = store.get("tailnets")
    row = tailnets.get(space_id) if isinstance(tailnets, dict) else None
    if not isinstance(row, Mapping) or row.get("closed") is True:
        return False
    if row.get("role") not in (None, "authority"):
        return False
    if _tailnet_authority_device_id(row) != getattr(daemon, "node_id", None):
        return False
    return row.get("tailnetId") in (None, "", space_id)


def find_verified_default_authority(
    candidates: list[tuple[str, Any]],
    space_id: str,
    *,
    request_fn: Callable[..., dict[str, Any]] | None = None,
) -> tuple[str, Any, str] | None:
    """Identify exactly one live local authority for the exact default UUID."""

    if not is_canonical_uuid4(space_id):
        return None
    call = request_fn or daemon_request
    matches: list[tuple[str, Any, str]] = []
    for slot, daemon in candidates:
        if not _daemon_is_local_authority(daemon, space_id):
            continue
        try:
            response = call(daemon, "org.list", {})
        except Exception:
            continue
        rows = response.get("orgs") if isinstance(response, Mapping) else None
        if not isinstance(rows, list):
            continue
        matching = [row for row in rows if isinstance(row, Mapping) and row.get("spaceId") == space_id]
        if len(matching) != 1 or matching[0].get("parent"):
            continue
        if matching[0].get("tailnetId") not in (None, "", space_id):
            continue
        org_name = str(matching[0].get("org") or matching[0].get("name") or "")
        if org_name:
            matches.append((slot, daemon, org_name))
    return matches[0] if len(matches) == 1 else None


def confirmed_delete_on_authority(
    authority: Any,
    org_name: str,
    *,
    step: str,
    item: str,
    request_fn: Callable[..., dict[str, Any]] | None = None,
) -> None:
    """Run confirmed ordinary org.delete on the verified live authority."""

    call = request_fn or daemon_request
    try:
        call(authority, "org.request_policy.set", {"org": org_name, "accept": False}, timeout=15.0)
    except Exception as error:
        raise_if_daemon_registry_fatal(error, step=step, item=item, method="org.request_policy.set", in_teardown=True)
    try:
        preview = call(authority, "org.delete", {"org": org_name}, timeout=15.0)
    except Exception as error:
        raise_if_daemon_registry_fatal(error, step=step, item=item, method="org.delete", in_teardown=True)
        raise ScenarioFailure("default delete preview failed", step=step, item=item, code="DEFAULT_CLEANUP_FAILED") from None
    op_id = preview.get("operationId") if isinstance(preview, Mapping) else None
    if not isinstance(preview, Mapping) or preview.get("ok") is False or not isinstance(op_id, str) or not op_id:
        raise ScenarioFailure("default delete preview returned no operationId", step=step, item=item, code="DEFAULT_CLEANUP_FAILED")
    try:
        result = call(authority, "org.delete", {"org": org_name, "confirmed": True, "operationId": op_id}, timeout=30.0)
    except Exception as error:
        raise_if_daemon_registry_fatal(error, step=step, item=item, method="org.delete", in_teardown=True)
        raise TeardownOutcomeUnknown("confirmed default delete outcome unknown", step=step, item=item, code="TEARDOWN_OUTCOME_UNKNOWN") from None
    if not is_confirmed_delete_result(result, expected_operation_id=op_id):
        raise TeardownOutcomeUnknown("confirmed default delete returned no completion", step=step, item=item, code="TEARDOWN_OUTCOME_UNKNOWN")


def _fatal(message: str, *, step: str, item: str, code: str, detail: str = "") -> RegistryFatalFailure:
    return RegistryFatalFailure(message, step=step, item=item, code=code, detail=detail)


def _verify_personal_creator(row: Mapping[str, Any], expected_uid: str, *, step: str, item: str) -> None:
    if row.get("type") != "personal":
        raise _fatal("default registry row is not personal", step=step, item=item, code="DEFAULT_NOT_PERSONAL")
    if row.get("creator") != expected_uid:
        raise _fatal("default registry creator does not match the verified account", step=step, item=item, code="DEFAULT_CREATOR_MISMATCH")


def _delete_exact(
    issuer: str,
    token: str,
    org_id: str,
    *,
    step: str,
    item: str,
    delete_fn: Callable[..., tuple[int, dict[str, Any]]],
) -> int:
    status, body = delete_fn(issuer, token, org_id)
    if status != 200 or body.get("deleted") is not True or body.get("id") != org_id:
        raise _fatal("creator registry delete failed", step=step, item=item, code="REGISTRY_API_FAILED", detail=f"http-status={status}")
    return status


class RunDefaultTracker:
    """Track verified accounts and exact run-owned default cleanup state."""

    def __init__(self) -> None:
        self._preexisting: dict[int, str | None] = {}
        self._run_owned_defaults: set[str] = set()
        self._tokens: dict[int, str] = {}
        self._uids: dict[int, str] = {}
        self._fatal_error: BaseException | None = None

    @property
    def fatal_triggered(self) -> bool:
        return self._fatal_error is not None

    def record_fatal(self, error: BaseException | None = None) -> None:
        if self._fatal_error is None:
            self._fatal_error = error or _fatal("staging org-registry unavailable", step="teardown", item="org-registry", code="REGISTRY_UNAVAILABLE")

    def has_snapshot(self, account_index: int) -> bool:
        return account_index in self._preexisting

    def preexisting_id(self, account_index: int) -> str | None:
        return self._preexisting.get(account_index)

    def record_preexisting(self, account_index: int, default_id: str | None) -> None:
        if account_index not in self._preexisting:
            self._preexisting[account_index] = default_id

    def record_run_owned_default(self, org_id: str) -> None:
        if is_canonical_uuid4(org_id):
            self._run_owned_defaults.add(org_id)

    def token_for(self, issuer: str, account: StagingAccount, *, protected: set[str], mint_fn: Callable[..., str] | None = None) -> str:
        cached = self._tokens.get(account.index)
        if cached:
            return cached
        mint = mint_fn or mint_mobe_access_token
        token = mint(issuer, account, account_index=account.index, protected=protected)
        self._tokens[account.index] = token
        return token

    def _uid_for(
        self,
        issuer: str,
        account: StagingAccount,
        token: str,
        *,
        protected: set[str],
        uid_fn: Callable[..., str] | None,
    ) -> str:
        cached = self._uids.get(account.index)
        if cached:
            return cached
        resolve = uid_fn or verified_account_uid
        uid = resolve(issuer, account, access_token=token, protected=protected)
        self._uids[account.index] = uid
        protected.update((uid, f"u.{uid}"))
        return uid

    def prepare_account_before_login(
        self,
        issuer: str,
        account: StagingAccount,
        *,
        protected: set[str],
        step: str,
        mint_fn: Callable[..., str] | None = None,
        get_default_fn: Callable[..., tuple[int, dict[str, Any] | None]] | None = None,
        uid_fn: Callable[..., str] | None = None,
        delete_fn: Callable[..., tuple[int, dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        """Delete one exact retained personal default before any fresh claim."""

        if self._fatal_error is not None:
            raise self._fatal_error
        item = f"accounts[{account.index}].default-org"
        try:
            if self.has_snapshot(account.index):
                raise _fatal("startup default check already completed for this account", step=step, item=item, code="STARTUP_DEFAULT_ALREADY_CHECKED")
            token = self.token_for(issuer, account, protected=protected, mint_fn=mint_fn)
            get_default = get_default_fn or registry_get_default
            status, row = get_default(issuer, token, step=step, item=item)
            current_id = parse_default_read_uuid(status, row, step=step, item=item, protected=protected)
            if current_id is None:
                self._preexisting[account.index] = None
                return {"defaultPresent": False, "deleted": False, "checkpoint": step, "registryHttpStatus": status}
            if current_id in self._run_owned_defaults:
                raise _fatal("startup refused to delete a run-owned default", step=step, item=f"accounts[{account.index}].default-org", code="STARTUP_DEFAULT_RUN_OWNED")
            uid = self._uid_for(issuer, account, token, protected=protected, uid_fn=uid_fn)
            _verify_personal_creator(row, uid, step=step, item=f"accounts[{account.index}].default-org")
            delete_status = _delete_exact(
                issuer, token, current_id, step=step, item=f"accounts[{account.index}].default-delete",
                delete_fn=delete_fn or registry_delete_org,
            )
            post_status, post_row = get_default(issuer, token, step=step, item=f"accounts[{account.index}].default-verify")
            post_id = parse_default_read_uuid(post_status, post_row, step=step, item=f"accounts[{account.index}].default-verify", protected=protected)
            if post_id is not None:
                raise _fatal("default remained after startup registry delete", step=step, item=f"accounts[{account.index}].default-verify", code="DEFAULT_ORG_LEFTOVER")
            self._preexisting[account.index] = None
            return {
                "defaultPresent": True, "deleted": True, "creatorVerified": True,
                "authorityNotRunOwned": True, "checkpoint": step,
                "registryDeleteHttpStatus": delete_status, "registryHttpStatus": post_status,
            }
        except ScenarioTimeout:
            raise
        except RegistryFatalFailure as error:
            self.record_fatal(error)
            raise
        except ScenarioFailure as error:
            failure = _fatal("startup default cleanup failed", step=error.step, item=error.item, code=error.code, detail=error.detail)
            self.record_fatal(failure)
            raise failure from None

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
        """Require the startup absence invariant before another fresh login."""

        if self._fatal_error is not None:
            raise self._fatal_error
        try:
            token = self.token_for(issuer, account, protected=protected, mint_fn=mint_fn)
            get_default = get_default_fn or registry_get_default
            status, row = get_default(issuer, token, step=step, item=f"accounts[{account.index}].default-org")
            current_id = parse_default_read_uuid(status, row, step=step, item=f"accounts[{account.index}].default-org", protected=protected)
            if current_id is not None:
                raise _fatal("unexpected default before fresh login", step=step, item=f"accounts[{account.index}].default-org", code="DEFAULT_ORG_LEFTOVER")
            self._preexisting[account.index] = None
            return None
        except Exception as error:
            if is_daemon_registry_fatal(error):
                self.record_fatal(error)
            raise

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
        delete_fn: Callable[..., tuple[int, dict[str, Any]]] | None = None,
        uid_fn: Callable[..., str] | None = None,
        expected_uuid: str | None = None,
    ) -> dict[str, Any]:
        """Delete a run-created default after confirmed live-authority teardown."""

        if self._fatal_error is not None:
            return {"cleaned": False, "skippedAfterFatalRegistry": True}
        if not self.has_snapshot(account.index):
            return {"cleaned": False, "skippedNoPreloginSnapshot": True}
        try:
            token = self.token_for(issuer, account, protected=protected, mint_fn=mint_fn)
            get_default = get_default_fn or registry_get_default
            status, row = get_default(issuer, token, step=step, item=f"accounts[{account.index}].default-cleanup")
            current_id = parse_default_read_uuid(status, row, step=step, item=f"accounts[{account.index}].default-cleanup", protected=protected)
            if current_id is None and expected_uuid is None:
                return {"cleaned": False, "absenceVerified": True, "checkpoint": step, "registryHttpStatus": status}
            if expected_uuid is not None and current_id != expected_uuid:
                raise _fatal("active default did not match the run-created UUID", step=step, item=f"accounts[{account.index}].default-cleanup", code="DEFAULT_ORG_CHANGED")
            if self.preexisting_id(account.index) is not None:
                raise _fatal("default was present before the scenario", step=step, item=f"accounts[{account.index}].default-cleanup", code="DEFAULT_NOT_RUN_CREATED")
            uid = self._uid_for(issuer, account, token, protected=protected, uid_fn=uid_fn)
            _verify_personal_creator(row, uid, step=step, item=f"accounts[{account.index}].default-cleanup")
            found = find_verified_default_authority(candidates, current_id, request_fn=request_fn)
            if found is None:
                raise _fatal("no verified live authority for run-created default teardown", step=step, item=f"accounts[{account.index}].default-authority", code="DEFAULT_AUTHORITY_UNAVAILABLE")
            slot, authority, org_name = found
            self.record_run_owned_default(current_id)
            confirmed_delete_on_authority(authority, org_name, step=step, item=f"accounts[{account.index}].default-delete", request_fn=request_fn)
            verify_item = f"accounts[{account.index}].default-verify"
            post_status, post_row = get_default(issuer, token, step=step, item=verify_item)
            post_id = parse_default_read_uuid(post_status, post_row, step=step, item=verify_item, protected=protected)
            result: dict[str, Any] = {"registryDeleteViaAuthority": post_id is None}
            if post_id is not None:
                if post_id != current_id:
                    raise _fatal("default changed after confirmed authority delete", step=step, item=verify_item, code="DEFAULT_ORG_CHANGED")
                _verify_personal_creator(post_row, uid, step=step, item=verify_item)
                result["registryDeleteHttpStatus"] = _delete_exact(
                    issuer, token, current_id, step=step, item=f"accounts[{account.index}].default-registry-delete",
                    delete_fn=delete_fn or registry_delete_org,
                )
                post_status, post_row = get_default(issuer, token, step=step, item=verify_item)
                if parse_default_read_uuid(post_status, post_row, step=step, item=verify_item, protected=protected) is not None:
                    raise _fatal("default remained after creator registry delete", step=step, item=verify_item, code="DEFAULT_ORG_LEFTOVER")
            return {
                **result, "cleaned": True, "authoritySlot": slot, "authorityDeleteConfirmed": True,
                "registryDeleteConfirmed": True, "absenceVerified": True, "checkpoint": step,
                "registryHttpStatus": post_status,
            }
        except ScenarioTimeout:
            raise
        except ScenarioFailure as error:
            if is_daemon_registry_fatal(error):
                self.record_fatal(error)
                raise
            failure = _fatal("default teardown could not be verified", step=error.step, item=error.item, code=error.code, detail=error.detail)
            self.record_fatal(failure)
            raise failure from None


def prepare_staging_defaults(
    tracker: RunDefaultTracker,
    config: Any,
    *,
    protected: set[str],
) -> dict[str, Any]:
    """Apply startup cleanup before the runner creates any isolated authority homes."""

    evidence: dict[str, Any] = {}
    for account in config.accounts:
        evidence[f"account{account.index}"] = tracker.prepare_account_before_login(
            config.staging_issuer, account, protected=protected, step="startup",
        )
    return evidence


def verify_final_defaults(
    tracker: RunDefaultTracker,
    config: Any,
    *,
    protected: set[str],
) -> dict[str, Any]:
    """Verify every configured account's default is absent without further deletion."""

    evidence: dict[str, Any] = {}
    for account in config.accounts:
        token = tracker.token_for(config.staging_issuer, account, protected=protected)
        status, row = registry_get_default(
            config.staging_issuer, token, step="final-verification", item=f"accounts[{account.index}].default-org",
        )
        current_id = parse_default_read_uuid(
            status, row, step="final-verification", item=f"accounts[{account.index}].default-org", protected=protected,
        )
        if current_id is not None:
            error = _fatal("default remained at final verification", step="final-verification", item=f"accounts[{account.index}].default-org", code="DEFAULT_ORG_LEFTOVER")
            tracker.record_fatal(error)
            raise error
        evidence[f"account{account.index}"] = {"absent": True, "registryHttpStatus": status}
    return evidence
