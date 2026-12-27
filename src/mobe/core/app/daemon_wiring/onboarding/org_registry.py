# Decision record (E1 composition seam for E2 default-org claim, 2026-12-14):
# - Provides an app-layer composition entry point for E2 login activation
#   without introducing any public RPC method or leaking registry credentials.
# - Login admission boundary (owner 2026-12-14): registry discovery, reservation
#   and identity checks finish before ``before_join`` publishes login success.
#   Ordinary org.request/org.join work then continues on the caller's tracked
#   driver or restore thread; success, pending and failure have separate daemon
#   log events. Every retry passes the discovery's captured principal to the ordinary request
#   binding seam. A claim-loser locator publication wait is itself admission, so
#   it starts after the same boundary; initial discovery and claim stay before it.
#   Login-owned discovery gives every admission one attempt before draining a
#   due-time queue of retries on that same thread. An explicit refusal ends the
#   retries of its organization; identity and shutdown fences stop the pass.
#   Calls without the callback keep the original synchronous error behavior.
# - Departure during a pass (2026-12-24, #2784): a pass can last minutes, and the
#   user may leave an organization meanwhile. Whether the account is out is read
#   again before each member row write, activation and join request, and once more
#   after the write. A departure is committed before its own row deletion, so either
#   the second read sees it and deletes the row, or that deletion comes later. If
#   the second read or its deletion fails, the row stays until the next pass, which
#   deletes it. Reading and writing share one lock with the join and leave notices,
#   so taking a row back never removes the row of a later join.
# - Join retries (member-device auto join, 2026-12-24, #2535): REQUEST_PENDING
#   is read again after the asked delay, unchanged, because an answer expires
#   within minutes. Every other answer that is neither a refusal nor a fence is
#   retried with a doubling backoff, never sooner than the service asked, with a
#   random spread added. Before every retry the local replica is checked, and a
#   backoff retry also reads the join address again. That read and the sidecar
#   start take time, so a departure is read once more right before the request.
#   One pass logs each failure
#   code once per organization. The claim-loser locator wait is not retried.
# - With acceptRequests off (2026-12-24), an unavailable mailbox address or a
#   refused registry write does not fail discovery or turning the switch off.
#   The registry keeps its address and the organization is marked unpublished,
#   so mailbox upkeep publishes it again. Identity failures always raise.
"""App-layer composition seam for E1 organization UUID claim."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
import random
import threading
import time
from typing import Any

from mobe.core.domain.cells.kinds.org.interface import (
    DefaultOrgClaimOutcome,
    org_create_intent,
    org_key_for_space_id,
    validate_name,
)
from mobe.core.domain.cells.kinds.org.network.request.operations import (
    activate_authority,
    claim_and_create_default_org,
    committed_org_deletion,
    default_create_intent,
    left_organization_ids,
    local_organizations,
    registry_directory_id,
)
from mobe.identity import (
    OrgRegistryError,
    OrgRegistryRecord,
    OrgRegistryUnavailable,
    is_canonical_uuid4,
    read_settings_username,
)
from mobe.kernel import DaemonRequestError, canonical_user_uri, ipc_errors

from .org_account_record import OrgAccountRecords
from .org_reregistration import OrgReregistration, is_missing_row


def claim_and_create_default_org_for_app(
    app: Any,
    org: str,
    *,
    registry_claim: Any | None = None,
    timeout: float | None = None,
    verified_default_org_id: str | None = None,
) -> DefaultOrgClaimOutcome:
    """Run the off-turn default-organization UUID claim and ordinary root create for ``app``."""

    port = registry_claim
    if port is None:
        admission = getattr(app, "org_request_admission", None)
        if admission is not None and callable(getattr(admission, "org_registry_claim", None)):
            port = admission.org_registry_claim()
    return claim_and_create_default_org(
        app,
        org,
        registry_claim=port,
        timeout=timeout,
        verified_default_org_id=verified_default_org_id,
    )


__all__ = ["DefaultOrgClaimOutcome", "claim_and_create_default_org_for_app"]


_REQUEST_DEADLINE_SECONDS = 30
_LOCATOR_WAIT_INTERVAL_SECONDS = 0.5
_BACKOFF_FIRST_SECONDS = 30
_BACKOFF_LIMIT_SECONDS = 3600
_REFUSED_JOIN_CODES = frozenset({
    ipc_errors.ORG_REQUESTS_CLOSED, "MEMBER_CONFLICT", "MEMBER_UNKNOWN", "MEMBER_REVOKED",
    "ORG_ACTION_NOT_AUTHORIZED", ipc_errors.ORG_REQUEST_OWNER_UNSUPPORTED,
})
_LOST_LOGIN_CODES = frozenset({"NOT_LOGGED_IN", "PRINCIPAL_MISMATCH"})


def discover_organizations_for_app(
    app: Any, *, before_join: Callable[[], None] | None = None
) -> None:
    lifecycle = getattr(getattr(app, "org_request_admission", None), "registry_lifecycle", None)
    if lifecycle is not None:
        lifecycle.discover(before_join=before_join)


class _RegistryUnavailableForRequest(DaemonRequestError):
    """A registry outage carrying the ordinary organization RPC error fields."""

    def __init__(self, code: str, message: str, unavailable: OrgRegistryUnavailable) -> None:
        super().__init__(code, message)
        self.registry_diagnostics = unavailable.diagnostics()


_IDENTITY_CODES = frozenset({ipc_errors.IDENTITY_CONFLICT, "PRINCIPAL_MISMATCH", "NOT_LOGGED_IN"})


def _registry_failure(error: OrgRegistryError) -> DaemonRequestError:
    code = ipc_errors.IDENTITY_CONFLICT if error.code == "PRINCIPAL_MISMATCH" else ipc_errors.DAEMON_ERROR
    message = f"organization registry failed ({error.code}: {error.detail})"
    if isinstance(error, OrgRegistryUnavailable):
        return _RegistryUnavailableForRequest(code, message, error)
    return DaemonRequestError(code, message)


def _retry_after_ms(error: Exception) -> int | None:
    value = getattr(error, "retry_after_ms", None)
    data = getattr(error, "data", None)
    if value is None and isinstance(data, Mapping):
        value = data.get("retryAfterMs")
    return value if type(value) is int and value >= 0 else None


class _PendingLoginJoin:
    """One organization's join in the tracked login discovery pass."""

    def __init__(self, record: OrgRegistryRecord, principal: Any) -> None:
        self.record = record
        self.principal = principal
        self.not_before = 0.0
        self.backoff = 0.0
        self.recheck = False
        self.logged_codes: set[str] = set()


class OrgRegistryLifecycle:
    """Coordinate discovery and postcommit writes over ordinary organization operations."""

    def __init__(self, admission: Any) -> None:
        self.admission = admission
        self.app = admission.app
        self.reregistration = OrgReregistration(self)
        self.account_records = OrgAccountRecords(self)
        self._own_row = threading.Lock()

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.app, "user_issuer", "") and not getattr(self.app, "network_isolated", False))

    def discover(
        self, *, before_join: Callable[[], None] | None = None, bound_principal: Any = None,
    ) -> None:
        if not self.enabled:
            return
        if bound_principal is not None and self.admission.principal() != bound_principal:
            raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "the home identity changed")
        joining = False
        join_org_id = ""

        def mark_join(org_id: str) -> None:
            nonlocal joining, join_org_id
            if before_join is not None:
                before_join()
            joining = before_join is not None
            join_org_id = org_id

        pending = [] if before_join is not None else None
        registry = None
        try:
            try:
                registry = self.admission.org_registry_claim()
                if registry is not None:
                    self._discover(
                        registry,
                        before_join=mark_join if before_join is not None else None,
                        pending=pending,
                        bound_principal=bound_principal,
                    )
            except _RegistryUnavailableForRequest as error:
                raise DaemonRequestError(
                    OrgRegistryUnavailable.code, "organization registry discovery failed", error.registry_diagnostics,
                ) from None
            except OrgRegistryUnavailable as error:
                raise DaemonRequestError(error.code, "organization registry discovery failed", error.diagnostics()) from None
            except OrgRegistryError as error:
                raise DaemonRequestError(error.code, "organization registry discovery failed") from None
            if pending is not None:
                self._drain_pending(registry, pending)
        except Exception as error:
            if not joining:
                raise
            self._log_join_failure(join_org_id, error)

    def _log_join_failure(self, org_id: str, error: Exception) -> None:
        code = getattr(error, "code", None)
        fields: dict[str, Any] = {
            "orgId": org_id,
            "code": code if isinstance(code, str) and code else ipc_errors.DAEMON_ERROR,
        }
        data = error.diagnostics() if isinstance(error, OrgRegistryUnavailable) else getattr(error, "data", None)
        if isinstance(data, Mapping):
            request_id = data.get("requestId")
            retry_after = data.get("retryAfterMs")
            if isinstance(request_id, str) and request_id:
                fields["requestId"] = request_id
            if type(retry_after) is int and retry_after >= 0:
                fields["retryAfterMs"] = retry_after
            if fields["code"] == OrgRegistryUnavailable.code:
                fields.update(OrgRegistryUnavailable.safe_diagnostics(
                    data.get("registryReason"), data.get("registryHttpStatus"),
                ))
        self.app._log("warn", "org", "org.request.failed", **fields)

    def _join_fence(self, error: Exception) -> bool:
        return self.app.stop_event.is_set() or getattr(error, "code", None) in {
            ipc_errors.IDENTITY_CONFLICT,
            ipc_errors.IDENTITY_UNBOUND,
        }

    def _schedule_retry(
        self, item: _PendingLoginJoin, error: Exception, pending: list[_PendingLoginJoin],
    ) -> bool:
        """Queue what one failed attempt calls for; False when the whole pass is over."""

        code = getattr(error, "code", None)
        if isinstance(error, DaemonRequestError) and code == ipc_errors.REQUEST_PENDING:
            self._defer_pending(item, error)
        elif self._join_fence(error) or code in _LOST_LOGIN_CODES:
            return False
        elif code in _REFUSED_JOIN_CODES:
            self._log_join_failure(item.record.org_id, error)
            return True
        else:
            self._back_off(item, error)
        pending.append(item)
        return True

    def _defer_pending(self, item: _PendingLoginJoin, error: DaemonRequestError) -> None:
        data = error.data if isinstance(error.data, Mapping) else {}
        request_id = data.get("requestId")
        retry_after = _retry_after_ms(error)
        if retry_after is None:
            retry_after = 5000
        fields: dict[str, Any] = {"orgId": item.record.org_id, "retryAfterMs": retry_after}
        if isinstance(request_id, str) and request_id:
            fields["requestId"] = request_id
        self.app._log("info", "org", "org.request.pending", **fields)
        item.backoff = 0.0
        item.recheck = False
        item.not_before = time.monotonic() + retry_after / 1000

    def _back_off(self, item: _PendingLoginJoin, error: Exception) -> None:
        item.backoff = min(item.backoff * 2, _BACKOFF_LIMIT_SECONDS) if item.backoff else _BACKOFF_FIRST_SECONDS
        wait = max(item.backoff, (_retry_after_ms(error) or 0) / 1000)
        item.not_before = time.monotonic() + wait + random.random() * wait / 2
        item.recheck = True
        code = str(getattr(error, "code", None) or ipc_errors.DAEMON_ERROR)
        if code not in item.logged_codes:
            item.logged_codes.add(code)
            self._log_join_failure(item.record.org_id, error)

    def _still_to_join(self, registry: Any, item: _PendingLoginJoin) -> bool:
        """Check local state, and on a backoff retry read the join address again; the mailbox may have been replaced."""

        self.require_current(item.principal)
        org_id = item.record.org_id
        replica = local_organizations(self.app).get(org_id)
        if org_id in left_organization_ids(self.app) or (
            replica is not None and (replica.attached or replica.seat == "removed")
        ):
            return False
        if not item.recheck:
            return True
        address = registry.get_join_address(org_id)
        if address is None:
            raise DaemonRequestError(ipc_errors.ORG_REQUESTS_CLOSED, "the organization has no published locator")
        item.record = replace(item.record, join_address=address)
        return True

    def _drain_pending(self, registry: Any, pending: list[_PendingLoginJoin]) -> None:
        while pending:
            item = min(pending, key=lambda entry: entry.not_before)
            if self.app.stop_event.wait(max(0.0, item.not_before - time.monotonic())):
                return
            pending.remove(item)
            try:
                if not self._still_to_join(registry, item):
                    continue
                self.app._start_forwarding_supervisor()
                if self._departed(item.record.org_id):
                    continue
                result = self.admission.request(
                    item.record.join_address,
                    deadline_seconds=_REQUEST_DEADLINE_SECONDS,
                    bound_principal=item.principal,
                )
                if result.get("spaceId") != item.record.org_id:
                    raise OrgRegistryUnavailable("response-mismatch")
            except Exception as error:
                if not self._schedule_retry(item, error, pending):
                    self._log_join_failure(item.record.org_id, error)
                    return
                continue
            self.app._log("info", "org", "org.request.joined", orgId=item.record.org_id)

    def require_current(self, principal: Any) -> None:
        if self.app.stop_event.is_set():
            raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "the daemon is stopping")
        if self.admission.principal() != principal:
            raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "the home identity changed")

    def _discover(
        self,
        registry: Any,
        *,
        before_join: Callable[[str], None] | None = None,
        pending: list[_PendingLoginJoin] | None = None,
        bound_principal: Any = None,
    ) -> None:
        principal = self.admission.principal()
        if bound_principal is not None and principal != bound_principal:
            raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "the home identity changed")
        known, undecided = self.reregistration.recover(registry, principal)
        default = next((row for row in known.values() if row.is_default_for_creator), None)
        local = local_organizations(self.app)
        left = left_organization_ids(self.app)
        self.require_current(principal)

        def claim(name, **kwargs):
            self.require_current(principal)
            result = self.admission.claim_and_create_default_org(name, registry_claim=registry, **kwargs)
            self.require_current(principal)
            return result

        def automatic(row):
            replica = local.get(row.org_id)
            if not row.creator or self._departed(row.org_id):
                return False
            self.require_current(principal)
            return activate_authority(self.admission, registry, row, principal, replica)

        fs = self.app._require_orgfs_runtime().facade

        def require_default_storage(org_id: str) -> None:
            refused_id = org_id if fs.has_refused_space(org_id) else None
            if refused_id is None and org_id in local:
                acl_id = fs.space_meta(org_id).get("aclSpaceId")
                if isinstance(acl_id, str) and fs.has_refused_space(acl_id):
                    refused_id = acl_id
            if refused_id is not None:
                raise DaemonRequestError(
                    ipc_errors.ORG_STORAGE_UNAVAILABLE,
                    "repair the storage and restart the daemon to recover the default organization. "
                    "To find a refused replica, run `mobe log --event orgfs.space`, then "
                    "`mobe org fs purge run <uuid>` if the local copy is no longer needed",
                    {"spaceId": refused_id},
                )

        default_name = self._default_creation_name(principal.uid)
        if default is None and undecided:
            if fs.has_refused_space():
                raise DaemonRequestError(
                    ipc_errors.ORG_STORAGE_UNAVAILABLE,
                    "repair the storage and restart the daemon to identify the default organization. "
                    "To find a refused replica, run `mobe log --event orgfs.space`, then "
                    "`mobe org fs purge run <uuid>` if the local copy is no longer needed",
                )
        elif default is None:
            outcome = claim(default_name)
            if outcome.created is not None:
                self._created_default(principal, registry, outcome, outcome.winning_org, fresh=True)
                local.pop(outcome.org_id, None)
            else:
                default = outcome.winning_org
                if default is None or default.org_id != outcome.org_id:
                    raise OrgRegistryUnavailable("response-mismatch")
                require_default_storage(default.org_id)
                if before_join is not None:
                    before_join(default.org_id)
                try:
                    default = self._wait_for_winner_locator(registry, default)
                except Exception as error:
                    if pending is None or self._join_fence(error):
                        raise
                    self._log_join_failure(default.org_id, error)
                else:
                    if not automatic(default):
                        self._request(
                            default,
                            principal,
                            required=True,
                            before_join=before_join,
                            join_announced=before_join is not None,
                            pending=pending,
                        )
        elif not self._reconcile_teardown(default, local, registry):
            if default.org_id not in left_organization_ids(self.app):
                require_default_storage(default.org_id)
            replica = local.get(default.org_id)
            creating = default_create_intent(self.app, org_key_for_space_id(default.org_id), default.org_id)
            if not creating and automatic(default):
                local.pop(default.org_id, None)
            elif (replica is not None and replica.attached) or creating:
                intent = org_create_intent(
                    self.app.mobe_home,
                    org_key_for_space_id(default.org_id),
                )
                pending_name = None if intent is None else intent.get("initialName")
                name = pending_name if isinstance(pending_name, str) else default_name
                outcome = claim(name, verified_default_org_id=default.org_id)
                self._created_default(principal, registry, outcome, default, fresh=outcome.winning_org is not None)
            elif default.org_id not in left_organization_ids(self.app):
                self._request(default, principal, required=True, before_join=before_join, pending=pending)

        for record in known.values():
            if record.is_default_for_creator:
                continue
            self.require_current(principal)
            if self._reconcile_teardown(record, local, registry):
                continue
            replica = local.get(record.org_id)
            if automatic(record):
                continue
            self.require_current(principal)
            if not self._drop_departed_row(registry, record.org_id):
                if replica is not None and replica.seat == "active" and not self.keep_member_row(registry, record.org_id):
                    continue
                if replica is None or not replica.attached:
                    target = record
                    if (
                        record.org_type == "personal"
                        and record.creator is None
                        and record.join_address is None
                    ):
                        try:
                            locator = registry.get_join_address(record.org_id)
                        except OrgRegistryError as error:
                            if error.code in {"PRINCIPAL_MISMATCH", "NOT_LOGGED_IN"}:
                                raise
                            locator = None
                        if locator is None:
                            continue
                        target = replace(record, join_address=locator)
                    self._request(target, principal, before_join=before_join, pending=pending)

        for org_id, replica in local.items():
            if org_id not in known and replica.seat == "active" and org_id not in left:
                if registry.get_join_address(org_id) is not None and not self._departed(org_id):
                    self.require_current(principal)
                    self.keep_member_row(registry, org_id)

    def _departed(self, org_id: str) -> bool:
        """Read now whether this account left the organization or was removed from it."""

        if org_id in left_organization_ids(self.app):
            return True
        replica = local_organizations(self.app, only=org_id).get(org_id)
        return replica is not None and replica.seat == "removed"

    def keep_member_row(self, registry: Any, org_id: str) -> bool:
        """Write this account's member row; take it back if the account departed meanwhile."""

        with self._own_row:
            registry.upsert_self(org_id)
            if not self._departed(org_id):
                return True
            registry.delete_self(org_id)
            return False

    def _drop_departed_row(self, registry: Any, org_id: str) -> bool:
        """Delete this account's member row if the account departed; tell whether it did."""

        with self._own_row:
            if not self._departed(org_id):
                return False
            registry.delete_self(org_id)
            return True

    def _default_creation_name(self, uid: str) -> str:
        username = read_settings_username(self.app.mobe_home)
        internal = username is None or username in {
            uid,
            f"u.{uid}",
            canonical_user_uri(uid),
        } or username.startswith("ou_")
        candidate = "我的个人组织" if internal else f"{username}的个人组织"
        try:
            return validate_name(candidate)
        except ValueError:
            return "我的个人组织"

    def _reconcile_teardown(self, record: OrgRegistryRecord, local: dict, registry: Any) -> bool:
        replica = local.get(record.org_id)
        if replica is None or record.creator is None:
            return False
        result = committed_org_deletion(self.app.mobe_home, replica.name)
        if result is None or result.get("spaceId") != record.org_id:
            return False
        if result.get("phase") == "complete":
            registry.delete_org(record.org_id)
        elif record.join_address is not None:
            registry.set_join_address(record.org_id, None)
        return True

    def _wait_for_winner_locator(self, registry: Any, winner: OrgRegistryRecord) -> OrgRegistryRecord:
        deadline = time.monotonic() + _REQUEST_DEADLINE_SECONDS
        while winner.join_address is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0 or self.app.stop_event.is_set():
                break
            row = registry.default_org(timeout=remaining)
            if row is None or row.org_id != winner.org_id:
                raise OrgRegistryUnavailable("response-mismatch")
            winner = row
            if winner.join_address is None:
                self.app.stop_event.wait(min(remaining, _LOCATOR_WAIT_INTERVAL_SECONDS))
        return winner

    def _request(
        self,
        record: OrgRegistryRecord,
        principal: Any,
        *,
        required: bool = False,
        before_join: Callable[[str], None] | None = None,
        join_announced: bool = False,
        pending: list[_PendingLoginJoin] | None = None,
    ) -> None:
        if record.join_address is None and not required:
            return
        self.require_current(principal)
        if before_join is not None and not join_announced:
            before_join(record.org_id)
        try:
            if record.join_address is None:
                raise DaemonRequestError(ipc_errors.ORG_REQUESTS_CLOSED, "the default organization has no published locator")
            self.app._start_forwarding_supervisor()
            if record.org_id in left_organization_ids(self.app):
                return
            result = self.admission.request(
                record.join_address,
                deadline_seconds=_REQUEST_DEADLINE_SECONDS,
                bound_principal=principal,
            )
            if result.get("spaceId") != record.org_id:
                raise OrgRegistryUnavailable("response-mismatch")
        except Exception as error:
            if pending is None or not self._schedule_retry(_PendingLoginJoin(record, principal), error, pending):
                raise
            return
        if before_join is not None:
            self.app._log("info", "org", "org.request.joined", orgId=record.org_id)

    def _created_default(
        self, principal: Any, registry: Any, outcome: Any, record: OrgRegistryRecord | None, *, fresh: bool,
    ) -> None:
        created = outcome.created
        if (
            record is None or not record.is_default_for_creator or created is None
            or outcome.org_id != record.org_id or created.get("spaceId") != record.org_id
        ):
            raise OrgRegistryUnavailable("response-mismatch")
        org = created["org"]
        if fresh:
            self.admission.set_policy(org, True, bound_principal=principal, registry_claim=registry)
        else:
            self._write_address(
                registry, record, org, may_wait=lambda: not self.admission.accepts_requests(org),
                require_current=lambda: self.require_current(principal),
            )
        self.require_current(principal)
        self.keep_member_row(registry, record.org_id)

    def _write_address(
        self, registry: Any, record: OrgRegistryRecord, org: str,
        *, may_wait: Callable[[], bool], require_current: Callable[[], None],
    ) -> None:
        try:
            locator = self.admission.locator(org)
        except DaemonRequestError as error:
            self._address_later(org, error, may_wait)
            return
        require_current()
        if locator is None or locator == record.join_address:
            return
        try:
            registry.set_join_address(record.org_id, locator)
        except OrgRegistryError as error:
            self._address_later(org, error, may_wait)

    def _address_later(
        self, org: str, error: DaemonRequestError | OrgRegistryError, may_wait: Callable[[], bool],
    ) -> None:
        if error.code in _IDENTITY_CODES or not may_wait():
            raise error
        self.app._log("info", "org", "org.registry.address_later", code=error.code)
        getattr(self.app, "_public_addresses", {}).pop(org, None)

    def policy_committed(
        self, org: str, space_id: str | None, *, bound_principal: Any = None, registry_claim: Any = None,
        address_may_wait: bool = False,
    ) -> None:
        if space_id is None or not self.enabled:
            return
        try:
            if bound_principal is not None:
                self.require_current(bound_principal)
            registry = self.admission.org_registry_claim() if registry_claim is None else registry_claim
            if registry is None:
                return
            record = registry.get_org(space_id)
            if record is None:
                known, _ = self.reregistration.recover(registry, bound_principal or self.admission.principal())
                record = known.get(space_id)
            if record is None:
                self.reregistration.request_check(space_id)
                return
            if record.creator is not None:
                if registry_directory_id(self.app, org) != space_id:
                    raise OrgRegistryUnavailable("response-mismatch")
                self._write_address(
                    registry, record, org, may_wait=lambda: address_may_wait,
                    require_current=lambda: None if bound_principal is None else self.require_current(bound_principal),
                )
        except OrgRegistryError as error:
            raise _registry_failure(error) from None

    def removal_subject(self, owner: str, seat: dict) -> str | None:
        from mobe.core.app.application.netendpoints.org_admission import _AdmitFailure
        from mobe.core.app.application.netendpoints.reconciliation.seats import pinned_seat_subject

        try:
            return pinned_seat_subject(self.app.mobe_home, seat, owner)
        except (_AdmitFailure, OSError, ValueError, KeyError):
            return None

    def _settle_own_row(self, registry: Any, action: str, org_id: str) -> None:
        """Write this account's row for what is true now; the notices may arrive in either order."""

        with self._own_row:
            left = org_id in left_organization_ids(self.app)
            if action == "leave":
                if left:
                    registry.delete_self(org_id)
                return
            if left:
                return
            try:
                registry.upsert_self(org_id)
            except OrgRegistryError as error:
                if not is_missing_row(error):
                    raise
                self.app._log("info", "org", "org.registry.member_pending", orgId=org_id)
                self.reregistration.request_check(org_id)

    def changed(self, action: str, result: dict, *, target: tuple[str, str] | None = None) -> None:
        if not self.enabled:
            return
        org_id = result.get("spaceId")
        if not is_canonical_uuid4(org_id):
            return
        if action in {"remove", "leave"} and result.get("phase") != "complete":
            return
        if action == "remove" and (
            target is None or target[0] != org_id or result.get("membershipAction") == "preserved"
        ):
            return
        if action == "delete" and result.get("orgfsMarked") is not True:
            return
        try:
            registry = self.admission.org_registry_claim()
            if registry is None:
                return
            if action == "create":
                registry.upsert_self(org_id)
            elif action in {"join", "leave"}:
                self._settle_own_row(registry, action, org_id)
            elif action in {"remove", "delete"}:
                record = registry.get_org(org_id)
                if record is not None and record.creator is not None:
                    if action == "remove":
                        registry.remove_member(org_id, target[1])
                    elif result.get("phase") == "complete":
                        registry.delete_org(org_id)
                    else:
                        registry.set_join_address(org_id, None)
        except OrgRegistryError as error:
            raise _registry_failure(error) from None
