# Decision record (registry rebuild, 2026-12-21, docs/design/org-registry-reregistration-2026-12-21.md):
# - The registry is an index that must be rebuildable from the organization
#   replicas. The owner's devices register a missing organization again with
#   its original UUID; member devices only restore their own member row.
# - The replicated marker says which organization is the account's default. A
#   registered type wins over it, because the registry cannot change a type.
# - Without a marker the default is inferred from the authority policy or the
#   default name. The owner can change both, so the inference counts only when
#   it names exactly one organization and every replica could be read. An
#   unreadable replica also blocks a new default. Otherwise nothing unmarked is registered
#   and no new default may be created: a wrong type cannot be corrected.
# - If a default claim conflicts and neither its registered type nor another
#   default is known, hold it as undecided and retry in the background.
# - Local organizations are read before the registry. A creation claims its
#   UUID first, so a creation that runs meanwhile is never seen as missing.
# - Login and the background check share one lock. The lock is taken after the
#   policy lock and never while calling back into policy operations.
# - No success is remembered: the registry can lose a row again at any time, so
#   every pass compares the seats with a fresh listing, and a finished check runs
#   again after a day. The listing proves a member row only for organizations of
#   other accounts, because the creator is listed without one; owned
#   organizations therefore submit their member row in every pass. ``_after`` is
#   only the position of a bounded pass, never a statement about the registry.
# - An organization can be left while the background check runs (#2784). The
#   shared ``keep_member_row`` looks again after each write and deletes the row
#   of a departed account. If that deletion fails, the row stays until the next
#   discovery pass: the check itself skips departed organizations.
# - Addresses are not published here. Forgetting that an address was published
#   makes the mailbox worker of the authority device publish it again.
"""Rebuild the organization registry of the bound account from local replicas."""

from __future__ import annotations

from collections.abc import Callable
import threading
import time
from typing import Any

from mobe.core.domain.cells.kinds.org.network.request.operations import (
    committed_org_deletion,
    left_organization_ids,
    local_organizations,
    mark_account_default,
    owned_organizations,
)
from mobe.identity import OrgRegistryConflict, OrgRegistryError, OrgRegistryRecord, OrgRegistryUnavailable

_PASS_LIMIT = 10
_FIRST_RETRY_SECONDS = 3600.0
_LAST_RETRY_SECONDS = 24 * 3600.0


def is_missing_row(error: Exception) -> bool:
    return isinstance(error, OrgRegistryUnavailable) and error.detail == "organization-not-registered"


def choose_types(
    missing: list[Any], has_default: bool, *, refused_space: bool = False,
) -> tuple[Any | None, list[Any], list[Any]]:
    """Split missing organizations into the default, the ordinary ones and the undecided ones."""

    unreadable = [item for item in missing if not item.readable]
    missing = sorted((item for item in missing if item.readable), key=lambda item: (item.created_at, item.space_id))
    marked = [item for item in missing if item.account_default is True]
    unmarked = [item for item in missing if item.account_default is None]
    inferred = [item for item in unmarked if item.resembles_default]
    if has_default:
        default, undecided = None, marked + inferred
    elif marked:
        default, undecided = marked[0], []
    elif len(inferred) == 1:
        default, undecided = inferred[0], []
    else:
        default, undecided = None, unmarked
    if (unreadable or refused_space) and default is not None and default.account_default is not True:
        default, undecided = None, unmarked
    held = {item.space_id for item in undecided}
    if default is not None:
        held.add(default.space_id)
    return default, [item for item in missing if item.space_id not in held], undecided + unreadable


class OrgReregistration:
    """Register missing organizations and restore this account's member rows."""

    def __init__(self, lifecycle: Any) -> None:
        self._lifecycle = lifecycle
        self._app = lifecycle.app
        self._lock = threading.Lock()
        self._due = 0.0
        self._delay = _FIRST_RETRY_SECONDS
        self._after = ""
        self._requested = ""

    def recover(self, registry: Any, principal: Any) -> tuple[dict[str, OrgRegistryRecord], bool]:
        """Return the registered organizations, and whether the default is still undecided."""

        with self._lock:
            known, undecided, complete = self._recover(registry, principal)
            if not complete:
                self._due = min(self._due, time.monotonic() + self._delay)
            return known, undecided

    def request_check(self, org_id: str) -> None:
        """Let the next worker pass start with ``org_id``, without waiting for a retry."""

        self._requested = org_id
        self._due, self._delay = 0.0, _FIRST_RETRY_SECONDS

    def check(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        """One bounded background pass; a finished check is repeated after a day."""

        if clock() < self._due or not self._lifecycle.enabled or self._app.stop_event.is_set():
            return
        self._due = float("inf")
        try:
            complete = self._check()
        except Exception as error:  # noqa: BLE001
            complete = False
            self._app._log("warn", "org", "org.registry.check_failed", errorClass=type(error).__name__)
        if complete:
            self._due = min(self._due, clock() + _LAST_RETRY_SECONDS)
            self._delay = _FIRST_RETRY_SECONDS
        else:
            self._due = min(self._due, clock() + self._delay)
            self._delay = min(2 * self._delay, _LAST_RETRY_SECONDS)

    def _check(self) -> bool:
        admission = self._lifecycle.admission
        principal = admission.principal()
        registry = admission.org_registry_claim()
        if registry is None:
            return True
        with self._lock:
            known, undecided, complete = self._recover(registry, principal)
            left = left_organization_ids(self._app)
            requested, self._requested = self._requested, ""
            seats = sorted((
                org_id for org_id, replica in local_organizations(self._app).items()
                if replica.seat == "active" and org_id not in left
                and (org_id > self._after or org_id == requested)
                and (org_id not in known or known[org_id].creator is not None)
            ), key=lambda org_id: (org_id != requested, org_id))
            self._after = ""
            for org_id in seats[:_PASS_LIMIT]:
                self._lifecycle.require_current(principal)
                try:
                    self._lifecycle.keep_member_row(registry, org_id)
                except OrgRegistryError as error:
                    if not is_missing_row(error):
                        raise
                    complete = False
            if len(seats) > _PASS_LIMIT:
                self._after = seats[_PASS_LIMIT - 1]
            return complete and not undecided and not self._after

    def _recover(self, registry: Any, principal: Any) -> tuple[dict[str, OrgRegistryRecord], bool, bool]:
        owned = owned_organizations(self._app)
        known = {record.org_id: record for record in registry.list_orgs()}
        self._lifecycle.require_current(principal)
        left = left_organization_ids(self._app)
        missing = []
        for org_id, item in owned.items():
            record = known.get(org_id)
            if record is not None:
                self._mark(item, record)
            elif org_id not in left and committed_org_deletion(self._app.mobe_home, item.name) is None:
                missing.append(item)
        fs = self._app._require_orgfs_runtime().facade

        def has_default() -> bool:
            return any(record.is_default_for_creator for record in known.values())

        refused = not has_default() and fs.has_refused_space()
        default, ordinary, undecided = choose_types(missing, has_default(), refused_space=refused)
        if default is not None:
            self._register(registry, principal, default, "personal", known)
            if default.space_id not in known:
                if has_default():
                    _, ordinary, undecided = choose_types(missing, True)
                else:
                    undecided.append(default)
        for item in ordinary[:_PASS_LIMIT]:
            self._register(registry, principal, item, "group", known)
        refused_default = refused and not has_default()
        incomplete = bool(undecided) or refused_default
        if incomplete:
            self._app._log(
                "warn", "org", "org.registry.undecided", count=len(undecided), refusedSpace=refused_default,
            )
        return known, incomplete and not has_default(), not incomplete and len(ordinary) <= _PASS_LIMIT

    def _register(self, registry: Any, principal: Any, item: Any, org_type: str, known: dict) -> None:
        self._lifecycle.require_current(principal)
        try:
            result = registry.claim_org(item.space_id, org_type=org_type)
            record = result.org
        except OrgRegistryConflict as error:
            record = registry.get_org(item.space_id) if error.remote_error == "org_type_mismatch" else None
            if record is None or record.creator is None:
                self._app._log("warn", "org", "org.registry.conflict", orgId=item.space_id)
                return
        known[record.org_id] = record
        if record.org_id != item.space_id:
            return
        self._mark(item, record)
        getattr(self._app, "_public_addresses", {}).pop(item.name, None)
        self._app._log("info", "org", "org.registry.registered_again", orgId=item.space_id)

    def _mark(self, item: Any, record: OrgRegistryRecord) -> None:
        if not item.readable or record.creator is None or item.account_default is record.is_default_for_creator:
            return
        try:
            mark_account_default(self._app, item.space_id, record.is_default_for_creator)
        except (OSError, ValueError, RuntimeError) as error:
            self._app._log("warn", "org", "org.registry.mark_failed", errorClass=type(error).__name__)


__all__ = ["OrgReregistration", "choose_types", "is_missing_row"]
