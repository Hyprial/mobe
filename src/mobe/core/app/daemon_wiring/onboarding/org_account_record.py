# Decision record (account record of an existing member, 2026-12-25,
# docs/design/member-device-auto-join-2026-12-24.md):
# - A device that joined with an ordinary invitation has no account on record,
#   so its authority leaves it out of the direct message roster. It proves the
#   account through the request mailbox and changes nothing else.
# - The mailbox worker runs this after every start and login; it serves members
#   as well as authorities. The worker also answers requests to this device, so
#   it only starts a step; the step runs on a thread of its own. There is at
#   most one step at a time, for one organization, and it ends by its deadline.
# - The roster is read through the one verified reader that direct messages use,
#   so a later change of the roster source covers this check too.
# - Only MEMBER_UNKNOWN from the roster asks for a proof. Any other failure to
#   read the roster is tried again later with a growing delay of at most an
#   hour. A longer wait that the issuer asks for is kept.
# - An approval alone does not finish an organization: the authority answers for
#   the root and skips a sub-organization it cannot record. The device reads the
#   roster again, and one that still leaves it out counts as a refusal.
# - A refusal is final until the next start or login: the authority may run an
#   older version, or the seat may belong to somebody else.
# - A failure is logged once per organization and login, however often it is
#   tried again; the steps of the request itself are not logged.
# - Nothing here is shown to the user or fails a login. Groups, files and the
#   organization itself do not depend on it.
"""Ask the authority to record the account of this device where it has none."""

from __future__ import annotations

from collections.abc import Callable
import threading
import time
from typing import Any

from mobe.core.domain.cells.kinds.org.network.request.operations import (
    local_organizations,
    organization_root,
)
from mobe.core.runtime.ports import Scope
from mobe.kernel import DaemonRequestError, ipc_errors

_DEADLINE_SECONDS = 30
_SCAN_SECONDS = 600.0
_FIRST_DELAY_SECONDS = 5.0
_LAST_DELAY_SECONDS = 3600.0
_FINAL = frozenset({
    "MEMBER_CONFLICT", "MEMBER_REVOKED", "MEMBER_UNKNOWN", "ORG_ACTION_NOT_AUTHORIZED",
    ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED, ipc_errors.ORG_REQUEST_OWNER_UNSUPPORTED,
})


def _listed(app: Any, space_id: str) -> bool:
    """Whether the roster of this organization has this device; raises when that is not known."""

    from mobe.core.app.application.messaging.direct_users import verified_roster

    errors: set[str] = set()
    view = verified_roster(app, app._require_orgfs_runtime().facade, space_id, errors=errors)
    if view is not None:
        return True
    code = min(errors, default="AUTHORITY_UNREACHABLE")
    if code == "MEMBER_UNKNOWN":
        return False
    raise DaemonRequestError(code, "the organization roster is not available")


class OrgAccountRecords:
    """Per-login progress for the organizations this device is a member of."""

    def __init__(self, lifecycle: Any) -> None:
        self._lifecycle = lifecycle
        self._app = lifecycle.app
        self._principal: Any = None
        self._scan_at = 0.0
        self._due: dict[str, tuple[float, float]] = {}
        self._done: set[str] = set()
        self._reported: set[str] = set()
        self._running: threading.Thread | None = None

    def check(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        """Start the next due step in the background; never waits or raises."""

        if not self._lifecycle.enabled or self._app.stop_event.is_set():
            return
        if self._running is not None and self._running.is_alive():
            return
        try:
            principal = self._lifecycle.admission.principal()
            if principal != self._principal:
                self._principal, self._scan_at, self._due, self._done = principal, 0.0, {}, set()
                self._reported = set()
            if clock() >= self._scan_at:
                self._scan_at = clock() + _SCAN_SECONDS
                attached = {key for key, item in local_organizations(self._app).items() if item.attached}
                self._due = {key: self._due.get(key, (0.0, _FIRST_DELAY_SECONDS)) for key in sorted(attached - self._done)}
        except Exception as error:  # noqa: BLE001
            self._report("check_failed", "", type(error).__name__)
            return
        space_id = min(self._due, key=lambda key: self._due[key][0], default=None)
        if space_id is None or clock() < self._due[space_id][0]:
            return
        self._running = threading.Thread(
            target=self._take, args=(space_id, principal, clock), name="org-account-record", daemon=True,
        )
        self._running.start()

    def _take(self, space_id: str, principal: Any, clock: Callable[[], float]) -> None:
        try:
            self._step(space_id, principal)
        except Exception as error:  # noqa: BLE001
            code = getattr(error, "code", None) or type(error).__name__
            if code not in _FINAL:
                if code != ipc_errors.REQUEST_PENDING:
                    self._report("waiting", space_id, code)
                self._later(space_id, error, clock())
                return
            self._report("refused", space_id, code)
        self._done.add(space_id)
        self._due.pop(space_id, None)

    def _report(self, event: str, space_id: str, code: str) -> None:
        if space_id not in self._reported:
            self._reported.add(space_id)
            self._app._log("warn", "org", f"org.account_record.{event}", spaceId=space_id, code=code)

    def _later(self, space_id: str, error: Exception, now: float) -> None:
        delay = self._due[space_id][1]
        data = getattr(error, "data", None)
        asked = data.get("retryAfterMs") if isinstance(data, dict) else None
        wait = max(delay, asked / 1000 if type(asked) is int else 0.0)
        self._due[space_id] = now + wait, min(2 * delay, _LAST_DELAY_SECONDS)

    def _step(self, space_id: str, principal: Any) -> None:
        app, admission = self._app, self._lifecycle.admission
        organization = local_organizations(app).get(space_id)
        if organization is None or not organization.attached:
            return
        root = organization_root(app, organization.name, space_id)
        service = app._tailnet_service
        table = service.status(service.bind(Scope(local_scope_id=root))).tailnet(root)
        if table is not None and table.role == "authority":
            return
        if _listed(app, space_id):
            return
        self._lifecycle.require_current(principal)
        address = admission.org_registry_claim().get_join_address(root)
        if address is None:
            raise LookupError("the organization has no published address")
        admission.record_account(address, deadline_seconds=_DEADLINE_SECONDS, bound_principal=principal)
        if not _listed(app, space_id):
            raise DaemonRequestError("MEMBER_UNKNOWN", "the organization does not list this device")
        app._log("info", "org", "org.account_record.recorded", spaceId=space_id)


__all__ = ["OrgAccountRecords"]
