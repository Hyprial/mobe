# Decision record (E1 composition seam for E2 default-org claim, 2026-12-14):
# - Provides an app-layer composition entry point for E2 login activation
#   without introducing any public RPC method or leaking registry credentials.
"""App-layer composition seam for E1 organization UUID claim."""

from __future__ import annotations

import time
from typing import Any

from mobe.core.domain.cells.kinds.org.interface import DefaultOrgClaimOutcome
from mobe.core.domain.cells.kinds.org.network.request.operations import (
    claim_and_create_default_org,
    committed_org_deletion,
    default_create_intent,
    left_organization_ids,
    local_organizations,
    registry_directory_id,
)
from mobe.identity import OrgRegistryError, OrgRegistryRecord, OrgRegistryUnavailable, is_canonical_uuid4, org_space_name
from mobe.kernel import DaemonRequestError, canonical_user_uri, ipc_errors, is_user_id_segment, keyed_cell_id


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


_DEFAULT_NAME_PREFIX = "group-personal-"
_REQUEST_DEADLINE_SECONDS = 30
_LOCATOR_WAIT_INTERVAL_SECONDS = 0.5


def discover_organizations_for_app(app: Any) -> None:
    lifecycle = getattr(getattr(app, "org_request_admission", None), "registry_lifecycle", None)
    if lifecycle is not None:
        lifecycle.discover()


class _RegistryUnavailableForRequest(DaemonRequestError):
    """A registry outage carrying the ordinary organization RPC error fields."""

    def __init__(self, code: str, message: str, unavailable: OrgRegistryUnavailable) -> None:
        super().__init__(code, message)
        self.registry_diagnostics = unavailable.diagnostics()


def _registry_failure(error: OrgRegistryError) -> DaemonRequestError:
    code = ipc_errors.IDENTITY_CONFLICT if error.code == "PRINCIPAL_MISMATCH" else ipc_errors.DAEMON_ERROR
    message = f"organization registry failed ({error.code}: {error.detail})"
    if isinstance(error, OrgRegistryUnavailable):
        return _RegistryUnavailableForRequest(code, message, error)
    return DaemonRequestError(code, message)


class OrgRegistryLifecycle:
    """Coordinate discovery and postcommit writes over ordinary organization operations."""

    def __init__(self, admission: Any) -> None:
        self.admission = admission
        self.app = admission.app

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.app, "user_issuer", "") and not getattr(self.app, "network_isolated", False))

    def discover(self) -> None:
        if not self.enabled:
            return
        try:
            registry = self.admission.org_registry_claim()
            if registry is not None:
                self._discover(registry)
        except _RegistryUnavailableForRequest as error:
            raise DaemonRequestError(
                OrgRegistryUnavailable.code, "organization registry discovery failed", error.registry_diagnostics,
            ) from None
        except OrgRegistryUnavailable as error:
            raise DaemonRequestError(error.code, "organization registry discovery failed", error.diagnostics()) from None
        except OrgRegistryError as error:
            raise DaemonRequestError(error.code, "organization registry discovery failed") from None

    def _discover(self, registry: Any) -> None:
        principal = self.admission.principal()
        known = {record.org_id: record for record in registry.list_orgs()}
        default = next((row for row in known.values() if row.is_default_for_creator), None)
        local = local_organizations(self.app)
        left = left_organization_ids(self.app)
        if self.admission.principal() != principal:
            raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "the home identity changed")
        default_name = self._default_creation_name(principal.uid)
        if default is None:
            outcome = self.admission.claim_and_create_default_org(default_name)
            if outcome.created is not None:
                self._created_default(registry, outcome, outcome.winning_org, fresh=True)
                local.pop(outcome.org_id, None)
            else:
                default = outcome.winning_org
                if default is None or default.org_id != outcome.org_id:
                    raise OrgRegistryUnavailable("response-mismatch")
                default = self._wait_for_winner_locator(registry, default)
                self._request(default, principal, required=True)
        elif not self._reconcile_teardown(default, local, registry):
            replica = local.get(default.org_id)
            if (
                (replica is not None and replica.attached)
                or default_create_intent(self.app, default_name, default.org_id)
            ):
                name = replica.name if replica is not None else default_name
                outcome = self.admission.claim_and_create_default_org(name, verified_default_org_id=default.org_id)
                self._created_default(registry, outcome, default, fresh=outcome.winning_org is not None)
            elif default.org_id not in left:
                self._request(default, principal, required=True)

        for record in known.values():
            if record.is_default_for_creator or self._reconcile_teardown(record, local, registry):
                continue
            replica = local.get(record.org_id)
            if record.org_id in left or (replica is not None and replica.seat == "removed"):
                registry.delete_self(record.org_id)
            else:
                if replica is not None and replica.seat == "active":
                    registry.upsert_self(record.org_id)
                if replica is None or not replica.attached:
                    self._request(record, principal)

        for org_id, replica in local.items():
            if org_id not in known and replica.seat == "active" and org_id not in left:
                if registry.get_join_address(org_id) is not None:
                    registry.upsert_self(org_id)

    def _default_creation_name(self, uid: str) -> str:
        subject = f"u.{uid}"
        if not is_user_id_segment(subject):
            raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "the account UID is invalid")
        stem = _DEFAULT_NAME_PREFIX + uid.replace("_", "-", 1)
        suffix = 1
        while True:
            ending = "" if suffix == 1 else f"-{suffix}"
            try:
                name = org_space_name(stem + ending)
            except ValueError:
                digest = keyed_cell_id("org", canonical_user_uri(subject), "personal-default-name").removeprefix("c.")
                stem = f"{_DEFAULT_NAME_PREFIX}ou-h-{digest}"
                name = org_space_name(stem + ending)
            record = committed_org_deletion(self.app.mobe_home, name)
            if record is None or record.get("phase") != "complete":
                return name
            suffix += 1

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

    def _request(self, record: OrgRegistryRecord, principal: Any, *, required: bool = False) -> None:
        if record.join_address is None:
            if required:
                raise DaemonRequestError(ipc_errors.ORG_REQUESTS_CLOSED, "the default organization has no published locator")
            return
        if self.admission.principal() != principal:
            raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "the home identity changed")
        self.app._start_forwarding_supervisor()
        result = self.admission.request(record.join_address, deadline_seconds=_REQUEST_DEADLINE_SECONDS)
        if result.get("spaceId") != record.org_id:
            raise OrgRegistryUnavailable("response-mismatch")

    def _created_default(self, registry: Any, outcome: Any, record: OrgRegistryRecord | None, *, fresh: bool) -> None:
        created = outcome.created
        if (
            record is None or not record.is_default_for_creator or created is None
            or outcome.org_id != record.org_id or created.get("spaceId") != record.org_id
        ):
            raise OrgRegistryUnavailable("response-mismatch")
        org = created["org"]
        if fresh:
            self.admission.set_policy(org, True)
        else:
            try:
                locator = self.admission.address(org)["address"]
            except DaemonRequestError as error:
                if error.code != ipc_errors.ORG_REQUESTS_CLOSED:
                    raise
            else:
                if locator != record.join_address:
                    registry.set_join_address(record.org_id, locator)
        registry.upsert_self(record.org_id)

    def policy_committed(self, org: str, accept: bool, space_id: str | None) -> None:
        if space_id is None or not self.enabled:
            return
        try:
            registry = self.admission.org_registry_claim()
            if registry is None:
                return
            record = registry.get_org(space_id)
            if record is not None and record.creator is not None:
                if registry_directory_id(self.app, org) != space_id:
                    raise OrgRegistryUnavailable("response-mismatch")
                locator = self.admission.address(org)["address"] if accept else None
                registry.set_join_address(space_id, locator)
        except OrgRegistryError as error:
            raise _registry_failure(error) from None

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
        if action == "leave" and org_id not in left_organization_ids(self.app):
            return
        if action == "delete" and result.get("orgfsMarked") is not True:
            return
        try:
            registry = self.admission.org_registry_claim()
            if registry is None:
                return
            if action in {"create", "join"}:
                registry.upsert_self(org_id)
            elif action == "leave":
                registry.delete_self(org_id)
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
