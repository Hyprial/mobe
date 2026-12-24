# Decisions (D4b, 2026-11-25): ``orgfs.remove`` passes a boolean
# ``permanent`` (default a soft removal; any other type is
# ``invalid-argument``) and ``orgfs.restore`` sends no ``version`` (design
# §1.1).
# Decisions (F1, node gate ruling, 2026-11-25):
# - The state runtime's node gate takes a ``device_owner_hint`` as its
#   bootstrap source.  The org cell roster cannot serve: only the owner holds
#   the cell, its devices are keyed by ``deviceUid`` rather than the OrgFS node
#   id, no production path writes a joining member's device into it, and a
#   member's read-only projection is the OrgFS directory itself.  The tailnet
#   roster can: the owner's authority records the member's device when the
#   invite is redeemed (before the OrgFS join), every node's sidecar answers
#   ``membership-status`` with ``owner``/``deviceId`` (the OrgFS node id) per
#   tailnet, and removal revokes the device.  ``TailnetDeviceOwners`` maps
#   active members only, caches one status for a few seconds (gate calls run
#   on sync threads), answers nothing when the sidecar fails or two tailnets
#   name different owners for one device.
# - Package S (2026-11-25): the journal runtime is deleted, so the hint is
#   bound on every runtime; there is no longer a second assembly branch.
#   ``orgfs.create`` no longer asks the runtime to broadcast the journal
#   outbox: the state runtime publishes every commit itself.
# - Package F5 (2026-11-25, O report §4): the org-context bridge is built with
#   the application's invalid-device quarantine, the one the network panel
#   uses, so a bad directory row is logged once per quiet window daemon-wide.
# - Cell permission boundary (2026-12-09, design cell-permission-boundary):
#   ``orgfs.invite`` / ``orgfs.remove_member`` on an org directory space
#   (sub-orgs included) are refused with ORGFS_ORG_SPACE_MEMBERSHIP_VIA_ORG,
#   naming ``org.invite`` / ``org.remove`` in ``use``.  Only the daemon
#   method is guarded: the org layer's own facade calls are unaffected.
#   ACL spaces keep their earlier external-mutation refusal.
# - Roster device check (coordinator ruling t1rd, 2026-12-24): a space of an
#   organization checks devices against the roster of that organization.  Only
#   a row that says ``tombstone`` removes a device; a missing row, a failed
#   read or an expired lease does not, and the last removal seen is kept
#   while the roster cannot be read.  Finding the organization can read a file
#   whose content is missing here; the search for a holder then asks this check
#   again, so a nested call answers from what is known.  Removals are read
#   through their own cache: a read for them must not decide how old the roster
#   is that the member check sees, or a device that just joined is refused.
#   Once a read for them failed, the pause of the member check holds for them.
#   The organization found for a space is kept with the roster it was found
#   under, so an answer that arrives late never counts for a newer roster.  It
#   is looked up again after the lifetime of a roster, also while no roster can
#   be read; a failed search is repeated after a short wait.
"""OrgFs runtime bridge: the orgfs.* IPC family, owner notices and the org-context bridge.

R2 (owner ruling 2026-11-19): an OrgFS owner notice to this node's owner is
logged as ``orgfs.owner_notice`` with its text and idempotency key and sent
nowhere; a notice to another space owner keeps the user-delivery transport.
"""

from __future__ import annotations
import json
from threading import Event, Lock, local
import time
from collections.abc import Callable
from dataclasses import asdict, is_dataclass
from mobe.core.edge.api.path_authz import PathPolicy, PathRefused, read_authorized_file
from mobe.core.edge.api.path_authz.write import (
    authorize_write_path,
    write_authorized_file,
)
from typing import Any, TYPE_CHECKING
from uuid import NAMESPACE_URL, uuid5
from mobe.kernel import capped_exponential, ipc_errors
from mobe.kernel import DaemonRequestError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.vocabulary import ORGFS_CONTENT_WAIT_S
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.domain.cells.interface import CELL_PATH_RULES
from mobe.core.domain.cells.kinds.org.network.state import (
    read_left_orgs,
    read_org_acl_grants,
)
from mobe.core.domain.cells.kinds.org.interface import has_deleted_org_document
from mobe.core.runtime.ports import AllLocal, MembershipSnapshot
from mobe.core.runtime.ports.interface import UserDeliveryRequest
from mobe.kernel import (
    canonical_user_uri,
)
from mobe.identity import (
    ORG_META_DOC,
    is_org_acl_space,
    org_from_space_name,
)
if TYPE_CHECKING:
    pass

from mobe.core.app.application.messaging.delivery.sends import _notice_fields, _notice_logged
from mobe.core.app.application.messaging.delivery.wake import observe_user_request
from mobe.core.edge.api.ipc.params import (
    JsonObject,
    _required_string,
)


_ORGFS_NOTICE_NAMESPACE = "orgfs"
_TAILNET_OWNERS_TTL_S = 5.0
_TAILNET_STATUS_TIMEOUT_S = 2.0
_SPACE_TAILNET_RETRY_S = 1.0


class TailnetDeviceOwners:
    """``node -> user principal`` from the active tailnet roster (node gate bootstrap)."""

    def __init__(
        self,
        status: Callable[[], MembershipSnapshot | dict[str, Any]],
        *,
        ttl: float = _TAILNET_OWNERS_TTL_S,
        clock: Callable[[], float] = time.monotonic,
        log: Callable[..., None] | None = None,
        tailnet_of: Callable[[str], str | None] | None = None,
    ) -> None:
        self._status = status
        self._tailnet_of = tailnet_of
        self._tailnets: dict[str, tuple[object, str | None, float]] = {}
        self._unresolved: set[str] = set()
        self._resolving = local()
        self._removals = None if tailnet_of is None else TailnetDeviceOwners(status, ttl=ttl, clock=clock, log=log)
        self._removed: dict[str, frozenset[str]] = {}
        self._ttl = ttl
        self._clock = clock
        self._log = log
        self._lock = Lock()
        self._owners: dict[str, str | None] = {}
        self._expires = float("-inf")
        self._failures = 0
        self._retry_at = float("-inf")
        self._refreshing: Event | None = None

    def __call__(self, node: str) -> str | None:
        return self.lookup_with_status(node)[0]

    def lookup_with_status(self, node: str) -> tuple[str | None, bool]:
        """Return the owner and whether this lookup lacked a readable roster."""

        owners = self._current()
        return (None, True) if owners is None else (owners.get(node), False)

    def removed_devices(self, space_id: str) -> frozenset[str]:
        """The devices marked removed in the roster of the organization ``space_id`` belongs to."""

        if self._tailnet_of is None or self._removals is None:
            return frozenset()
        if self._clock() >= self._retry_at or not self._removals._failures:
            self._removals._current()
        with self._removals._lock:
            removed = self._removals._removed
        if not any(removed.values()):
            return frozenset()
        roster, tailnet, until = self._tailnets.get(space_id, (None, space_id, 0.0))
        due = roster is not removed or self._clock() >= until
        if due and not getattr(self._resolving, "active", False):
            self._resolving.active = True
            until, found, directory = self._clock() + self._ttl, False, space_id
            try:
                tailnet, found = self._tailnet_of(space_id), True
                self._unresolved.discard(space_id)
            except Exception as exc:  # noqa: BLE001 - the last known organization of the space stands
                until, directory = self._clock() + _SPACE_TAILNET_RETRY_S, getattr(exc, "directory", space_id)
                if space_id not in self._unresolved:
                    self._unresolved.add(space_id)
                    self._emit("orgfs.gate.space-tailnet-unresolved", spaceId=space_id, detail=str(exc))
            finally:
                self._resolving.active = False
            with self._lock:
                if not found:
                    tailnet = self._tailnets.get(space_id, (None, space_id))[1]
                    tailnet = directory if tailnet == space_id else tailnet
                self._tailnets[space_id] = (removed, tailnet, until)
        return removed.get(tailnet or "", frozenset())

    def _current(self) -> dict[str, str | None] | None:
        with self._lock:
            now = self._clock()
            if now < self._expires:
                return self._owners
            if now < self._retry_at:
                return None
            leader = self._refreshing is None
            if self._refreshing is None:
                self._refreshing = Event()
            pending = self._refreshing
        if not leader:
            if not pending.wait(_TAILNET_STATUS_TIMEOUT_S):
                return None
            with self._lock:
                if self._clock() < self._expires:
                    return self._owners
                return None if self._failures else {}
        try:
            return self._refresh()
        finally:
            with self._lock:
                pending.set()
                self._refreshing = None

    def _refresh(self) -> dict[str, str | None] | None:
        try:
            status = self._status()
            unavailable = isinstance(status, MembershipSnapshot) and status.source == "unavailable"
            owners = None if unavailable else self._parse(status)
        except Exception as exc:  # noqa: BLE001 - an unreadable roster gives no hint
            self._record_failure(
                code=getattr(exc, "code", type(exc).__name__),
                cause=getattr(exc, "cause", None),
            )
            return None
        if owners is None:
            self._record_failure(code="unavailable")
            return None
        rows = status.to_dict() if isinstance(status, MembershipSnapshot) else status
        removed = {
            str(row.get("tailnetId")): frozenset(
                member["deviceId"] for member in row.get("members") or ()
                if member.get("state") == "tombstone" and member.get("deviceId")
            ) for row in rows.get("tailnets") or ()
        }
        with self._lock:
            self._owners = owners
            self._removed = removed
            self._expires = self._clock() + self._ttl
            self._failures = 0
            self._retry_at = float("-inf")
            return owners

    def _record_failure(self, *, code: str, cause: str | None = None) -> None:
        with self._lock:
            self._failures += 1
            delay = capped_exponential(1.0, 5.0, self._failures - 1)
            self._retry_at = self._clock() + delay
        fields: dict[str, object] = {"code": code}
        if cause is not None:
            fields["cause"] = cause
        self._emit("orgfs.gate.roster-unavailable", **fields)

    def _parse(self, status: MembershipSnapshot | dict[str, Any]) -> dict[str, str | None]:
        from mobe.core.edge.services.tailnet import active_members

        owners: dict[str, str | None] = {}
        members = list(active_members(status))
        if isinstance(status, MembershipSnapshot):
            members.extend(row.replica_peer.to_dict() for row in status.tailnets if row.replica_peer)
        for member in members:
            device = member.get("deviceId")
            owner = member.get("owner")
            if not isinstance(device, str) or not device or not isinstance(owner, str) or not owner:
                continue
            principal = owner if owner.startswith("user:") else canonical_user_uri(owner)
            if device in owners and owners[device] != principal:
                self._emit("orgfs.gate.roster-conflict", deviceId=device)
                owners[device] = None
            elif device not in owners:
                owners[device] = principal
        return owners

    def _emit(self, event: str, **fields: object) -> None:
        if self._log is not None:
            self._log("warn", event, **fields)


_ORG_CONTEXT_READ_METHODS = frozenset(
    {
        "orgfs.export",
        "orgfs.ls",
        "orgfs.read",
        "orgfs.stat",
    }
)

_ORGFS_MUTATING_METHODS = frozenset(
    {
        "orgfs.checkout",
        "orgfs.create",
        "orgfs.import",
        "orgfs.invite",
        "orgfs.join",
        "orgfs.mkdir",
        "orgfs.move",
        "orgfs.remove",
        "orgfs.remove_member",
        "orgfs.restore",
        "orgfs.space_purge",
        "orgfs.write",
    }
)

_ORGFS_READ_METHODS = frozenset(
    {
        "orgfs.export",
        "orgfs.ls",
        "orgfs.members",
        "orgfs.read",
        "orgfs.resolve",
        "orgfs.spaces",
        "orgfs.stat",
        "orgfs.status",
        "orgfs.trash",
        "orgfs.watch",
    }
)


#: ACL-space mutations the owner-node entry gate may admit: content only.
#: Membership and lifecycle (create/invite/join/remove_member/purge/serve/
#: unban/checkout) stay exclusively with the daemon's internal org lifecycle.
_ORG_ACL_CONTENT_WRITE_METHODS = frozenset(
    {
        "orgfs.import",
        "orgfs.mkdir",
        "orgfs.move",
        "orgfs.remove",
        "orgfs.restore",
        "orgfs.write",
    }
)

#: The reserved name suffix binding ``group-NAME-acl`` to org ``group-NAME``
#: (kept in lockstep with ``is_org_acl_space`` / the service's ``create``).
_ORG_ACL_SPACE_SUFFIX = "-acl"


def _org_of_directory_space(fs: Any, params: JsonObject) -> str | None:
    space_id = params.get("spaceId")
    if not isinstance(space_id, str):
        return None
    for space in fs.spaces():
        if space.space_id == space_id:
            return org_from_space_name(space.name)
    return None


def _targets_org_acl_space(fs: Any, method: str, params: JsonObject) -> bool:
    if method == "orgfs.create":
        return is_org_acl_space(params.get("name"))
    space_id = params.get("spaceId")
    if not isinstance(space_id, str):
        return False
    return any(
        space.space_id == space_id and is_org_acl_space(space.name)
        for space in fs.spaces()
    )



#: Largest local file ``orgfs.import`` copies into a space in one call.
ORGFS_IMPORT_MAX_BYTES = 64 * 1024 * 1024
#: Export uses the same registered one-call transfer bound as import.
ORGFS_EXPORT_MAX_BYTES = ORGFS_IMPORT_MAX_BYTES


def _authorized_or_refused(action: Callable[[], Any]) -> Any:
    try:
        return action()
    except PathRefused as refused:
        data: dict[str, Any] = {"reason": refused.reason}
        if refused.path is not None:
            data["path"] = refused.path
        if refused.size_bytes is not None:
            data["sizeBytes"] = refused.size_bytes
        raise DaemonRequestError(
            ipc_errors.ATTACHMENT_PATH_REFUSED, str(refused), data
        ) from refused

class _OrgFsBridgeMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    @classmethod
    def _orgfs_json(cls, value: Any) -> Any:
        if is_dataclass(value):
            return {
                ("contentState" if key == "content_state" else key): (
                    cls._orgfs_json(item)
                )
                for key, item in asdict(value).items()
            }
        if isinstance(value, tuple):
            return [cls._orgfs_json(item) for item in value]
        if isinstance(value, list):
            return [cls._orgfs_json(item) for item in value]
        if isinstance(value, dict):
            return {
                str(key): cls._orgfs_json(item)
                for key, item in value.items()
            }
        return value

    def _orgfs_space_binding_state(
        self, space_id: str
    ) -> dict[str, object] | None:
        runtime = self._orgfs_runtime
        if runtime is None:
            return None
        info = next(
            (item for item in runtime.facade.spaces() if item.space_id == space_id),
            None,
        )
        if info is None:
            return None
        org = org_from_space_name(info.name, space_id=info.space_id)
        if org is None and is_org_acl_space(info.name):
            org = info.name.removesuffix("-acl")
        if org is None:
            return None
        directory = next(
            (item for item in runtime.facade.spaces() if org_from_space_name(item.name, space_id=item.space_id) == org),
            None,
        )
        if directory is None:
            deleted = runtime._deleted_org_state(org)
            return {"org": org, "state": deleted or "missing"}
        try:
            text, _version = runtime.facade.read_text(
                directory.space_id, ORG_META_DOC
            )
            metadata = json.loads(text)
        except Exception:
            return {"org": org, "state": "unknown"}
        state = metadata.get("state") if isinstance(metadata, dict) else None
        return {"org": org, "state": str(state or "unknown")}

    def _require_orgfs_runtime(self) -> OrgFsRuntime:
        if self._orgfs_runtime is None:
            self._orgfs_runtime = OrgFsRuntime(
                self.state_dir,
                node_id=self.node_id,
                author=(
                    self.owner
                    if self.owner.startswith("user:")
                    else canonical_user_uri(self.owner)
                ),
                logger=lambda level, event, **fields: self._log(
                    level, "orgfs", event, **fields
                ),
                owner_notifier=self._notify_orgfs_owner,
                excluded_orgs=lambda: frozenset(read_left_orgs(self.mobe_home)),
                space_binding_state=self._orgfs_space_binding_state,
                deleted_org_document=has_deleted_org_document,
                announce_instrumentation_enabled=getattr(
                    self, "_trace_presence_enabled", False
                ),
                actor_host=self._actor_hosts.host_for("orgfs"),
                on_remote_document=self._notify_replicated_history,
                scheduler=getattr(self, "_maintenance_scheduler", None),
                path_rules=CELL_PATH_RULES,
            )
            from mobe.core.app.application.messaging.orgfs_binding import space_tailnet

            self._orgfs_runtime.bind_device_owner_hint(TailnetDeviceOwners(
                lambda: self._tailnet_service.status(AllLocal(), deadline=_TAILNET_STATUS_TIMEOUT_S),
                log=self._orgfs_runtime.logger,
                tailnet_of=lambda space_id: space_tailnet(self._orgfs_runtime.facade, space_id),
            ))
        return self._orgfs_runtime

    def _bind_orgfs_transport(self, transport: Any, **presence: Any) -> None:
        from mobe.core.app.application.messaging.orgfs_binding import registration_room, spaces_bound_first

        runtime = self._require_orgfs_runtime()
        runtime.bind_transport(
            transport,
            registration_room=registration_room(transport),
            bind_first=lambda: spaces_bound_first(runtime.facade),
            **presence,
        )

    def resolve_cell_runtime(self) -> Any:
        from mobe.core.app.composition.cells import cell_runtime

        return cell_runtime(self)

    def current_cell_runtime(self) -> Any:
        return getattr(self, "_cell_runtime", None)


    def _notify_orgfs_owner(
        self, owner: str, event: str, details: dict[str, object]
    ) -> None:
        """Deliver resident-replica integrity alarms to the space owner."""

        owner_name = owner.removeprefix("user:")
        own = owner_name == self.owner
        if not own and self._user_delivery is None:
            self._log(
                "warn",
                "orgfs",
                "orgfs.owner-notice.unavailable",
                owner=owner,
                notice=event,
                **details,
            )
            return
        stable = json.dumps(details, sort_keys=True, separators=(",", ":"))
        message_id = str(
            uuid5(NAMESPACE_URL, f"mobe:orgfs:{owner}:{event}:{stable}")
        )
        try:
            request = UserDeliveryRequest(
                message_id=message_id,
                idempotency_key=f"{_ORGFS_NOTICE_NAMESPACE}:{event}:{message_id}",
                owner=owner_name,
                sender=self._dispatch_service_actor,
                message=(
                    f"orgfs resident replica reported {event}: "
                    f"{stable}"
                ),
                conversation_id=f"{_ORGFS_NOTICE_NAMESPACE}:{details.get('spaceId', 'unknown')}",
            )
            observe_user_request(self, "orgfs-owner-notice", request, daemon_notice=True)
            if own:
                self._log("warn", "daemon", "orgfs.owner_notice", **_notice_fields(request))
                outcome = _notice_logged(request)
            else:
                outcome = self._user_delivery.deliver(request)
        except Exception as exc:  # noqa: BLE001 - integrity path must still reject
            self._log(
                "warn",
                "orgfs",
                "orgfs.owner-notice.failed",
                owner=owner,
                notice=event,
                detail=str(exc),
            )
            return
        self._log(
            "info" if outcome.accepted else "warn",
            "orgfs",
            (
                "orgfs.owner-notice.delivered"
                if outcome.accepted
                else "orgfs.owner-notice.failed"
            ),
            owner=owner,
            notice=event,
            messageId=outcome.message_id,
        )

    def _require_org_context_bridge(self) -> Any:
        if self._org_context_bridge is None:
            from mobe.core.domain.cells.kinds.org.orgfs_migration import OrgContextOrgFsBridge

            self._org_context_bridge = OrgContextOrgFsBridge(
                self.mobe_home,
                self._require_orgfs_runtime(),
                logger=lambda level, event, **fields: self._log(
                    level, "org", event, **fields
                ),
                invalid_devices=self._org_directory_quarantine,
            )
        return self._org_context_bridge

    def dispatch_orgfs(
        self, method: str, params: JsonObject, *, trusted_origin: str | None = None
    ) -> Any:
        from mobe.core.domain.messaging.interface import RecordOutcomeUnknown, after_save, unknown_commit_state
        from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError

        runtime = self._require_orgfs_runtime()
        fs = runtime.facade
        if (
            method in _ORGFS_MUTATING_METHODS
            and method != "orgfs.space_purge"
            and _targets_org_acl_space(fs, method, params)
        ):
            self._admit_org_acl_mutation(fs, method, params, trusted_origin)
        if method == "orgfs.invite" or method == "orgfs.remove_member":
            org = _org_of_directory_space(fs, params)
            if org is not None:
                replacement = "org.invite" if method == "orgfs.invite" else "org.remove"
                raise DaemonRequestError(
                    ipc_errors.ORGFS_ORG_SPACE_MEMBERSHIP_VIA_ORG,
                    f"{org} is an org space; change its members with {replacement}",
                    {"method": method, "org": org, "use": replacement},
                )

        if method in _ORG_CONTEXT_READ_METHODS and "sessionRef" in params:
            self._fence_interactive_session(self._mcp_actor(params), params)

        def required(name: str) -> str:
            return _required_string(params.get(name), name)

        def saved_json(value: Any) -> Any:
            with after_save():
                return self._orgfs_json(value)

        def content_wait_seconds() -> float:
            raw = params.get("waitSeconds", ORGFS_CONTENT_WAIT_S)
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise OrgFsError(
                    "invalid-argument",
                    {"message": "waitSeconds must be a number from 0 to 120"},
                )
            value = float(raw)
            if value != value or value < 0 or value > 120:
                raise OrgFsError(
                    "invalid-argument",
                    {"message": "waitSeconds must be a number from 0 to 120"},
                )
            return value

        def with_content_wait(
            space_id: str, operation: Callable[[], Any]
        ) -> Any:
            wait_seconds = content_wait_seconds()
            started = time.monotonic()
            deadline = started + wait_seconds
            while True:
                try:
                    return operation()
                except OrgFsError as exc:
                    if exc.code != ipc_errors.ORGFS_CONTENT_PENDING:
                        raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        details = dict(exc.details)
                        details["waitedSeconds"] = max(
                            0.0, time.monotonic() - started
                        )
                        raise OrgFsError(exc.code, details) from exc
                    node = str(exc.details.get("node", ""))
                    node_id = node[3:] if node.startswith("id:") else node
                    runtime.await_content(
                        space_id,
                        node_id,
                        deadline_monotonic=deadline,
                    )
                    remaining = deadline - time.monotonic()
                    if remaining > 0:
                        time.sleep(min(0.25, remaining))

        try:
            if method == "orgfs.spaces":
                return {"spaces": self._orgfs_json(fs.spaces())}
            if method == "orgfs.create":
                from mobe.core.domain.cells.kinds.org.orgfs_migration import ORG_CONTEXT_SPACE_NAME

                info = fs.create_space(required("name"))
                with after_save():
                    if info.name == ORG_CONTEXT_SPACE_NAME:
                        self._require_org_context_bridge().publish_accepted()
                    return self._orgfs_json(info)
            if method == "orgfs.resolve":
                return {"nodes": self._orgfs_json(fs.resolve(required("spaceId"), required("path")))}
            if method == "orgfs.ls":
                node = str(params.get("path", params.get("node", "")))
                recursive = params.get("recursive", False)
                if type(recursive) is not bool:
                    raise OrgFsError(
                        "invalid-argument",
                        {"message": "recursive must be a boolean"},
                    )
                return {
                    "nodes": self._orgfs_json(
                        fs.listdir(required("spaceId"), node, recursive=recursive)
                    )
                }
            if method == "orgfs.stat":
                node = str(params.get("node", params.get("path", "")))
                return self._orgfs_json(fs.stat(required("spaceId"), node))
            if method == "orgfs.read":
                space_id = required("spaceId")
                node = str(params.get("node", params.get("path", "")))

                def read() -> Any:
                    info = fs.stat(space_id, node)
                    if info.kind == "doc":
                        text, version = fs.read_text(space_id, node)
                        if len(text.encode()) > 2 * 1024 * 1024:
                            raise OrgFsError("too-large", {"use": "export"})
                        return {"node": self._orgfs_json(info), "text": text, "version": version}
                    content = fs.read_bytes(space_id, node)
                    if len(content) > 2 * 1024 * 1024:
                        raise OrgFsError("too-large", {"use": "export"})
                    import base64

                    return {"node": self._orgfs_json(info), "contentB64": base64.b64encode(content).decode("ascii")}

                return with_content_wait(space_id, read)
            if method == "orgfs.write":
                space_id = required("spaceId")
                node = str(params.get("node", params.get("path", "")))
                has_text = "text" in params
                has_bytes = "contentB64" in params
                if has_text == has_bytes:
                    raise OrgFsError("invalid-argument", {"message": "provide exactly one of text or contentB64"})
                if has_text:
                    text = params.get("text")
                    if not isinstance(text, str):
                        raise OrgFsError("invalid-argument", {"message": "text must be a string"})
                    result = fs.write_text(
                        space_id,
                        node,
                        text,
                        base_version=params.get("baseVersion"),
                        expect_version=params.get("expectVersion"),
                        create_only=params.get("createOnly") is True,
                    )
                else:
                    import base64

                    try:
                        content = base64.b64decode(required("contentB64"), validate=True)
                    except ValueError as exc:
                        raise OrgFsError("invalid-argument", {"message": "contentB64 is invalid"}) from exc
                    result = fs.write_bytes(
                        space_id, node, content, expect_version=params.get("expectVersion")
                    )
                return saved_json(result)
            if method == "orgfs.export":
                space_id = required("spaceId")
                node = str(params.get("node", params.get("path", "")))
                destination = required("destination")
                policy = self._orgfs_path_policy(params, method, trusted_origin)
                _authorized_or_refused(
                    lambda: authorize_write_path(destination, policy)
                )

                def export() -> Any:
                    info = fs.stat(space_id, node)
                    if info.size is not None and info.size > ORGFS_EXPORT_MAX_BYTES:
                        raise OrgFsError(
                            "too-large",
                            {"maxBytes": ORGFS_EXPORT_MAX_BYTES, "use": "export"},
                        )
                    data = fs.read_bytes(space_id, node)
                    if len(data) > ORGFS_EXPORT_MAX_BYTES:
                        raise OrgFsError(
                            "too-large",
                            {"maxBytes": ORGFS_EXPORT_MAX_BYTES, "use": "export"},
                        )
                    _authorized_or_refused(
                        lambda: write_authorized_file(
                            destination,
                            data,
                            policy,
                            overwrite=params.get("overwrite") is True,
                        )
                    )
                    return self._orgfs_json(info)

                return with_content_wait(space_id, export)
            if method == "orgfs.import":
                policy = self._orgfs_path_policy(params, method, trusted_origin)
                source = _authorized_or_refused(
                    lambda: read_authorized_file(
                        required("source"), policy, max_bytes=ORGFS_IMPORT_MAX_BYTES
                    )
                )
                return saved_json(
                    fs.write_bytes(
                        required("spaceId"),
                        str(params.get("node", params.get("path", ""))),
                        source.data,
                    )
                )
            if method == "orgfs.mkdir":
                return saved_json(fs.mkdir(required("spaceId"), required("path")))
            if method == "orgfs.move":
                return saved_json(
                    fs.move(
                        required("spaceId"),
                        str(params.get("sourcePath", params.get("source", ""))),
                        str(params.get("destinationPath", params.get("destination", ""))),
                    )
                )
            if method == "orgfs.remove":
                permanent = params.get("permanent", False)
                if type(permanent) is not bool:
                    raise OrgFsError(
                        "invalid-argument", {"message": "permanent must be a boolean"}
                    )
                fs.remove(
                    required("spaceId"),
                    str(params.get("node", params.get("path", ""))),
                    permanent=permanent,
                )
                return {"ok": True}
            if method == "orgfs.trash":
                return {"nodes": self._orgfs_json(fs.trash(required("spaceId"), int(params.get("limit", 100))))}
            if method == "orgfs.restore":
                return saved_json(
                    fs.restore(
                        required("spaceId"),
                        required("node"),
                        recursive=bool(params.get("recursive", True)),
                    )
                )
            if method == "orgfs.status":
                return self._orgfs_json(runtime.status(required("spaceId")))
            if method == "orgfs.space_purge":
                return runtime.purge_space(required("spaceId"))
            if method == "orgfs.checkout":
                enabled = params.get("enabled")
                if type(enabled) is not bool:
                    raise OrgFsError(
                        "invalid-argument", {"message": "enabled must be a boolean"}
                    )
                return self._orgfs_json(
                    runtime.checkout(required("spaceId"), enabled)
                )
            if method == "orgfs.watch":
                return {
                    "events": self._orgfs_json(
                        runtime.watch_events(
                            required("spaceId"),
                            str(params.get("glob", "*")),
                            str(params["sinceVersion"]) if params.get("sinceVersion") is not None else None,
                        )
                    )
                }
            if method == "orgfs.invite":
                return saved_json(
                    fs.invite(
                        required("spaceId"), required("user"), str(params.get("mode", "rw"))
                    )
                )
            if method == "orgfs.remove_member":
                fs.remove_member(required("spaceId"), required("user"))
                return {"ok": True}
            if method == "orgfs.members":
                from .direct_users import member_listing

                return member_listing(self, fs, required("spaceId"))
            if method == "orgfs.join":
                info = fs.join(required("spaceId"))
                from mobe.core.domain.cells.kinds.org.orgfs_migration import ORG_CONTEXT_SPACE_NAME

                if info.name == ORG_CONTEXT_SPACE_NAME:
                    self._require_org_context_bridge().publish_accepted()
                return self._orgfs_json(info)
        except (OrgFsError, RecordOutcomeUnknown) as exc:
            state = unknown_commit_state(exc)
            if state is not None:
                message = (
                    "OrgFS write was saved but follow-up work failed."
                    if state == "saved"
                    else "OrgFS write outcome is unknown."
                )
                raise ipc_errors.SubmitOutcomeUnknownError(message, {"commitState": state}) from exc
            if isinstance(exc, OrgFsError):
                message = exc.message if method == "orgfs.space_purge" and exc.code == "space-purge-refused" else str(exc)
                raise DaemonRequestError(exc.code, message, exc.details) from exc
            raise
        except (TypeError, ValueError) as exc:
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(exc)) from exc
        raise DaemonRequestError(ipc_errors.METHOD_NOT_FOUND, f"unknown orgfs method: {method}")

    def _admit_org_acl_mutation(
        self,
        fs: Any,
        method: str,
        params: JsonObject,
        trusted_origin: str | None,
    ) -> None:
        """Every ACL-space mutation stops here unless the entry gate admits it.

        Only content writes are gatable, and only on the owner node (the one
        whose daemon owner is the space owner): the default admits the owner's
        terminal, plus agents the owner explicitly granted via ``org.acl.grant``.  Everything else — membership and
        lifecycle methods anywhere, any mutation on a member replica — keeps
        the flat external-mutation refusal from the daemon-owned ACL spaces
        ruling (a member replica could never get such a write admitted by the
        other replicas anyway).
        """

        external = DaemonRequestError(
            ipc_errors.ORGFS_ACL_SPACE_EXTERNAL_MUTATION,
            "ACL spaces can be changed only by the daemon's internal org lifecycle",
            {"method": method},
        )
        if method not in _ORG_ACL_CONTENT_WRITE_METHODS:
            raise external
        space_id = params.get("spaceId")
        space = next(
            (item for item in fs.spaces() if item.space_id == space_id), None
        )
        if space is None:
            raise external
        author = (
            self.owner
            if str(self.owner).startswith("user:")
            else canonical_user_uri(self.owner)
        )
        if space.owner != author:
            raise external
        org = space.name.removesuffix(_ORG_ACL_SPACE_SUFFIX)
        entry = self._org_acl_entry_caller(
            params, method=method, trusted_origin=trusted_origin
        )
        if entry is None:
            raise DaemonRequestError(
                ipc_errors.ORG_ACL_WRITE_DENIED,
                "ACL-space writes need the owner's terminal or an agent "
                "session the owner granted",
                {"method": method, "org": org, "reason": "caller-not-authenticated"},
            )
        kind, subject = entry
        if kind == "terminal":
            return
        if self._org_acl_grant_active(org, subject):
            return
        raise DaemonRequestError(
            ipc_errors.ORG_ACL_WRITE_DENIED,
            f"agent {subject} is not granted to write the ACL space of {org}",
            {"method": method, "org": org, "caller": subject, "reason": "not-granted"},
        )

    def _org_acl_entry_caller(
        self, params: JsonObject, *, method: str, trusted_origin: str | None
    ) -> tuple[str, str] | None:
        """Classify the authenticated caller for ACL entry decisions (#1166).

        ``("terminal", user)`` — the local operator speaking as itself;
        ``("agent", actor)`` — any authenticated agent identity (operator
        ``onBehalfOf`` included);
        ``None`` — nothing authenticated.
        """

        try:
            caller = self._authenticated_message_caller(
                params, method=method, trusted_origin=trusted_origin
            )
        except DaemonRequestError:
            return None
        if caller.via == "operator":
            if caller.on_behalf_of is None:
                return ("terminal", caller.sender)
            return ("agent", caller.on_behalf_of)
        if caller.via == "session":
            return ("agent", caller.subject)
        if caller.via == "daemon" and trusted_origin in (None, "daemon"):
            # A genuine in-process call under an agent identity: judge the
            # agent it speaks for.  The unauthenticated observe-mode socket
            # claim shares this ``via`` but keeps trusted_origin == "ipc" and
            # falls through to None.
            return ("agent", caller.subject)
        return None

    def _org_acl_grant_active(self, org: str, actor: str) -> bool:
        now_ms = int(time.time() * 1000)
        grants = read_org_acl_grants(self.mobe_home, now_ms=now_ms)
        return actor in grants.get(org, {})

    def _orgfs_path_policy(
        self, params: JsonObject, method: str, trusted_origin: str | None
    ) -> PathPolicy:
        """The caller's local-file authorization for orgfs import/export (#1169).

        The same rule as message attachments (path_authz): a session may use
        its own workspace and registered cwd, the operator anywhere outside
        the mobe home and state dir, and nobody else any local file.
        """

        try:
            caller = self._authenticated_message_caller(
                params, method=method, trusted_origin=trusted_origin
            )
        except DaemonRequestError as error:
            if error.code != ipc_errors.SENDER_NOT_AUTHENTICATED:
                raise
            raise DaemonRequestError(
                ipc_errors.ATTACHMENT_PATH_REFUSED,
                f"{method} needs an authenticated agent session or the local "
                "operator identity to touch a local file",
                {"reason": "caller-not-authenticated"},
            ) from error
        policy = self._attachment_policy(caller, trusted_origin)
        if policy is None:
            raise DaemonRequestError(
                ipc_errors.ATTACHMENT_PATH_REFUSED,
                f"{method} needs an authenticated agent session or the local "
                "operator identity to touch a local file",
                {"reason": "caller-not-authenticated"},
            )
        return policy

    def _ipc_orgfs(
        self, method, params, _trusted_message_origin: str | None = None
    ) -> Any:
        return self.dispatch_orgfs(
            method, params, trusted_origin=_trusted_message_origin
        )
