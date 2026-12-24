# Decision record (phase D, package D1, 2026-11-25):
# - Plan §5 first row: a new mutating method of the state host must run on
#   the space's command loop.  ``state_command`` is ``_facade_locked``'s
#   space-state branch for methods that the legacy ``_SPACE_STATE_METHODS``
#   set does not name (``apply_remote``, ``repair_frontiers``,
#   ``update_space_meta``, F4's ``blob_arrived``) or names with a different signature
#   (``remove(permanent=)``); ``StateDispatch`` freezes
#   them into their own command values and dispatches them back.  A nested
#   call on the lane only takes the space lock, as ``_facade_locked`` does.
# - ``update_space_meta`` is a write the legacy set leaves off the command
#   loop, so the legacy host neither reserves effect custody for it nor
#   publishes it (C4 report §12-1).  On the state host it is a command and its
#   commit is published like every other (design §2.5 step 3).
# - Every space command brackets the registry's pin scope (design §2.5).  Since
#   #1547 G5 the bracket is ``_space_command_scope``, inside the worker's one
#   space-lock hold: unpinning no longer takes the space lock a second time.
#   The same bracket publishes the command's committed text snapshots (G2).
# - Design §4.7 / §9 R12: ``SpaceSyncHost`` is the ``SyncHost`` of one space.
#   ``read_vectors`` reads the immutable vector table without the space lock
#   and only falls back to the lock for content documents not in it;
#   ``read_update`` and ``pending_content`` hold the space lock on the calling
#   thread; ``apply_remote`` goes through the command loop and maps its
#   ``resource-exhausted`` to ``Pending("dependency")``.  The node gate is the
#   caller's callback (§3.5); ``requester_allowed`` reads the member cache;
#   ``requester_removed`` (§9.2) reads the removed-row cache of the same refresh.
# - ``pending_content`` first verifies a bounded batch of unverified documents
#   (§9 R4) and, outside the lock, submits the frontier repairs that
#   verification found (§4.2).
# - Package F6 (R3-1): ``local_member`` is this facade's author being a
#   current member of the space, read from the same member cache as
#   ``requester_allowed``; a space not (or no longer) held answers false.
"""Command-loop plumbing, admission view and ``SyncHost`` of the state host."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from functools import wraps
import inspect
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Callable, Iterator, Mapping, Sequence

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError, NodeRef, require_space_owner
from mobe.core.edge.adapters.storage.replicated_spaces.document.journal import described
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _Space, _facade_locked
from mobe.core.edge.adapters.storage.replicated_spaces.membership import Pending, ProtectionPolicy
from mobe.core.edge.adapters.storage.replicated_spaces.membership.snapshot import (
    AdmissionState,
    encode_snapshot,
    load_snapshot,
    member_snapshot,
    write_refusal,
)
from mobe.core.edge.adapters.storage.replicated_spaces.sync.interface import QueryRefused
from mobe.core.runtime.ports import SpaceAdmissionSnapshot, SpaceMember

if TYPE_CHECKING:
    from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs
    from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import DocRegistry

EMPTY_VECTOR = b"\x00"


@dataclass(frozen=True, slots=True)
class _ApplyRemote:
    space_id: str
    doc_id: str
    update: bytes
    expected_vector: bytes
    peer: str


@dataclass(frozen=True, slots=True)
class _StateRemove:
    space_id: str
    node: NodeRef
    permanent: bool
    expect_version: str | None


@dataclass(frozen=True, slots=True)
class _RepairFrontiers:
    space_id: str
    doc_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _InviteIfMemberRow:
    space_id: str
    user: str
    mode: str
    expected: SpaceMember | None
    added_at: str


@dataclass(frozen=True, slots=True)
class _UpdateSpaceMeta:
    space_id: str
    values: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class _BlobArrived:
    space_id: str
    digest: str


@dataclass(frozen=True, slots=True)
class _InstallAdmissionSnapshot:
    space_id: str
    snapshot: SpaceAdmissionSnapshot
    expected_version: int | None
    replica: bool


_STATE_METHODS = frozenset({
    "invite_if_member_row",
    "apply_remote", "blob_arrived", "install_admission_snapshot", "remove", "repair_frontiers", "update_space_meta",
    "_install_replica_admission_snapshot",
})


def state_command(method: Callable[..., Any]) -> Callable[..., Any]:
    """Run a state-host mutation as a command on its space's command loop."""

    @wraps(method)
    def command(self: Any, *args: Any, **kwargs: Any) -> Any:
        if getattr(self._space_state_context, "running", False):
            with self._space_lock(str(args[0])):
                return method(self, *args, **kwargs)
        return self._submit_space_state(method, args, kwargs)

    return command


class StateDispatch:
    """Freeze and dispatch the state host's own space commands."""

    def _make_space_operation(
        self, method: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> Any:
        name = method.__name__
        if name not in _STATE_METHODS:
            return super()._make_space_operation(method, args, kwargs)
        bound = inspect.signature(method).bind(self, *args, **kwargs)
        bound.apply_defaults()
        values = bound.arguments
        if name == "apply_remote":
            return _ApplyRemote(
                values["space_id"],
                str(values["doc_id"]),
                bytes(values["update"]),
                bytes(values["expected_vector"]),
                str(values["peer"]),
            )
        if name == "remove":
            return _StateRemove(
                values["space_id"],
                values["node"],
                bool(values["permanent"]),
                values["expect_version"],
            )
        if name == "invite_if_member_row":
            expected = values["expected"]
            user, mode, added_at = values["user"], values["mode"], values["added_at"]
            if any(type(value) is not str for value in (user, mode, added_at)) or (
                expected is not None and type(expected) is not SpaceMember
            ):
                raise OrgFsError("invalid-argument")
            return _InviteIfMemberRow(values["space_id"], user, mode, expected, added_at)
        if name == "update_space_meta":
            raw = values["values"]
            frozen = MappingProxyType(dict(raw)) if isinstance(raw, Mapping) else raw
            return _UpdateSpaceMeta(values["space_id"], frozen)
        if name in {"install_admission_snapshot", "_install_replica_admission_snapshot"}:
            snapshot = values["snapshot"]
            expected = values["expected_version"]
            if type(snapshot) is not SpaceAdmissionSnapshot or (expected is not None and type(expected) is not int):
                raise OrgFsError("invalid-argument", {"reason": "invalid-admission-snapshot"})
            return _InstallAdmissionSnapshot(
                values["space_id"], snapshot, expected, name == "_install_replica_admission_snapshot",
            )
        if name == "blob_arrived":
            return _BlobArrived(values["space_id"], str(values["digest"]))
        return _RepairFrontiers(values["space_id"], tuple(values["doc_ids"]))

    def _execute_space_operation(self, operation: Any) -> object:
        if isinstance(operation, _ApplyRemote):
            return type(self).apply_remote.__wrapped__(
                self,
                operation.space_id,
                operation.doc_id,
                operation.update,
                operation.expected_vector,
                operation.peer,
            )
        if isinstance(operation, _StateRemove):
            return type(self).remove.__wrapped__(
                self,
                operation.space_id,
                operation.node,
                permanent=operation.permanent,
                expect_version=operation.expect_version,
            )
        if isinstance(operation, _RepairFrontiers):
            return type(self).repair_frontiers.__wrapped__(self, operation.space_id, operation.doc_ids)
        if isinstance(operation, _InviteIfMemberRow):
            return type(self).invite_if_member_row.__wrapped__(
                self, operation.space_id, operation.user, operation.mode,
                expected=operation.expected, added_at=operation.added_at,
            )
        if isinstance(operation, _UpdateSpaceMeta):
            return type(self).update_space_meta.__wrapped__(self, operation.space_id, operation.values)
        if isinstance(operation, _InstallAdmissionSnapshot):
            method = (
                type(self)._install_replica_admission_snapshot if operation.replica
                else type(self).install_admission_snapshot
            )
            return method.__wrapped__(
                self, operation.space_id, operation.snapshot, expected_version=operation.expected_version,
            )
        if isinstance(operation, _BlobArrived):
            return type(self).blob_arrived.__wrapped__(self, operation.space_id, operation.digest)
        return super()._execute_space_operation(operation)

    @contextmanager
    def _space_command_scope(self, space_id: str, operation: object) -> Iterator[None]:
        with self._lock:
            registry = self._registries.get(space_id)
        if registry is None:
            yield
            return
        registry.begin_command()
        try:
            yield
        finally:
            try:
                self._publish_snapshots(space_id, registry, operation)
            except BaseException as exc:
                registry.snapshots = {}
                self._log("warn", "orgfs.snapshots.publish-failed", spaceId=space_id, error=described(exc))
            finally:
                try:
                    self._deliver_changes(space_id)
                finally:
                    registry.end_command()


class AdmissionViewOf:
    """``AdmissionView`` over the current state of one space (design §3.6)."""

    def __init__(self, facade: "LocalOrgFs", space: _Space) -> None:
        self._facade = facade
        self._space = space
        self.space_id = space.info.space_id
        self.space_name = space.info.name
        self.owner = space.info.owner

    def member_mode(self, user: str) -> str | None:
        member = self._space.members.get(user)
        return member.mode if member is not None else None

    def tree_row(self, node_id: str) -> Mapping[str, object] | None:
        node = self._space.nodes.get(node_id)
        return None if node is None else self._row(node.node_id)

    def node_for_doc(self, doc_id: str) -> Mapping[str, object] | None:
        node = self._facade._doc_node(self._space, doc_id)
        return None if node is None else self._row(node.node_id)

    def path_of(self, node_id: str) -> str | None:
        if node_id not in self._space.nodes:
            return None
        return self._facade._path(self._space, node_id)

    def _row(self, node_id: str) -> Mapping[str, object]:
        node = self._space.nodes[node_id]
        stored = self._space.tree.row(node_id) or {}
        value = dict(stored)
        value.update(
            {
                "node_id": node.node_id,
                "parent": node.parent,
                "name": node.name,
                "kind": node.kind,
                "doc_id": node.doc_id,
                "deleted": node.deleted,
            }
        )
        return value


class StateAdmission:
    """Read, validate and install the space admission snapshot."""

    @_facade_locked
    def read_admission_snapshot(self, space_id: str) -> SpaceAdmissionSnapshot | None:
        return self._registry(space_id).admission_snapshot

    @_facade_locked
    def _admission_description(self, space_id: str, requester: str) -> bytes:
        space = self._space(space_id)
        require_space_owner(self.author, space.info)
        members = self.read_space_members(space_id)
        if not any(row.principal == requester and row.removed_at is None for row in members.rows):
            raise OrgFsError("not-a-member", {"spaceId": space_id})
        snapshot = self._registry(space_id).admission_snapshot
        if snapshot is None or snapshot.member_revision != members.revision:
            raise OrgFsError("unavailable", {"reason": "admission-description-unavailable"})
        return encode_snapshot(snapshot)

    @state_command
    def install_admission_snapshot(
        self, space_id: str, snapshot: SpaceAdmissionSnapshot, *, expected_version: int | None
    ) -> SpaceAdmissionSnapshot:
        space = self._space(space_id)
        require_space_owner(self.author, space.info)
        return self._replace_admission_snapshot(space_id, snapshot, expected_version, replica=False)

    @state_command
    def _install_replica_admission_snapshot(
        self, space_id: str, snapshot: SpaceAdmissionSnapshot, *, expected_version: int | None
    ) -> SpaceAdmissionSnapshot:
        return self._replace_admission_snapshot(space_id, snapshot, expected_version, replica=True)

    def _replace_admission_snapshot(
        self, space_id: str, snapshot: SpaceAdmissionSnapshot, expected_version: int | None, *, replica: bool,
    ) -> SpaceAdmissionSnapshot:
        space = self._space(space_id)
        registry = self._registry(space_id)
        members = self.read_space_members(space_id)
        current = registry.admission_snapshot
        if snapshot.space_id != space_id:
            raise OrgFsError("invalid-argument", {"reason": "admission-space-mismatch"})
        if snapshot.owner != space.info.owner or (current is not None and current.owner != snapshot.owner):
            raise OrgFsError("not-owner", {"spaceId": space_id})
        version = current.version if current is not None else None
        if version != expected_version or snapshot.member_revision != members.revision:
            raise OrgFsError("stale-write", {"spaceId": space_id, "actualVersion": version})
        if snapshot.version <= (version or 0):
            raise OrgFsError("stale-write", {"spaceId": space_id, "actualVersion": version})
        active = {row.principal: row.mode for row in members.rows if row.removed_at is None}
        if replica and self.author not in active:
            raise OrgFsError("not-a-member", {"spaceId": space_id})
        if any(principal not in active or (mode == "rw" and active[principal] != "rw")
               for principal, mode in snapshot.members):
            raise OrgFsError("not-a-member", {"spaceId": space_id})
        self._validate_admission_bindings(space, snapshot)
        store = registry.store
        if not isinstance(store, AdmissionState):
            raise OrgFsError("unavailable", {"reason": "admission-store-unavailable"})
        try:
            store.replace_admission(encode_snapshot(snapshot))
        except OSError as error:
            try:
                registry.admission_snapshot = load_snapshot(store, space_id)
            except (OSError, TypeError, ValueError):
                registry.broken = True
            raise OrgFsError("unavailable", {"reason": "admission-commit-unknown"}) from error
        registry.admission_snapshot = snapshot
        self._notify_meta_watchers(space)
        return snapshot

    def _validate_admission_bindings(self, space: _Space, snapshot: SpaceAdmissionSnapshot) -> None:
        if not snapshot.documents and not snapshot.sections:
            return
        legacy = ProtectionPolicy.from_view(AdmissionViewOf(self, space))
        for binding in snapshot.sections:
            path = binding.root_path
            if not legacy.valid_section(binding):
                raise OrgFsError("protected-path", {"path": path, "reason": "invalid-admission-binding"})
            try:
                root = self._one(space, path)
            except OrgFsError as error:
                if error.code != "unknown-doc":
                    raise OrgFsError("protected-path", {"path": path, "reason": "invalid-admission-binding"}) from error
            else:
                if root.node_id != binding.root_node_id or root.kind != "dir":
                    raise OrgFsError("protected-path", {"path": path, "reason": "invalid-admission-binding"})
        for binding in snapshot.documents:
            path = binding.path
            node = space.nodes.get(binding.node_id)
            rule = legacy.rule_for_path(path)
            doc_rule = legacy.rule_for_doc(binding.doc_id)
            if (
                node is None or node.deleted or node.kind != "doc" or node.doc_id != binding.doc_id
                or self._path(space, binding.node_id) != path
                or rule is None or not rule.valid or doc_rule is None or not doc_rule.valid
                or legacy.identity_error(binding.node_id, path, {"kind": "doc", "doc_id": binding.doc_id}) is not None
                or any(not legacy.allows(rule, author) or not legacy.allows(doc_rule, author) for author in binding.authors)
            ):
                raise OrgFsError("protected-path", {"path": path, "reason": "invalid-admission-binding"})

    def _admission_write_refusal(self, space: _Space, author: str) -> str | None:
        installed = self._registry(space.info.space_id).admission_snapshot
        if installed is None:
            return None
        return write_refusal(installed, member_snapshot(space.info.space_id, space.info.owner, space.meta), author)


class SpaceSyncHost:
    """The ``SyncHost`` of one space of a ``LocalOrgFs`` (design §4.7)."""

    def __init__(
        self, facade: "LocalOrgFs", space_id: str, node_gate: Callable[[str], bool]
    ) -> None:
        self._facade = facade
        self.space_id = space_id
        self._node_gate = node_gate

    def read_vectors(self, doc_ids: Sequence[str]) -> Mapping[str, bytes]:
        registry = self._facade._registry(self.space_id)
        table = registry.vectors
        result = {doc_id: table[doc_id] for doc_id in doc_ids if doc_id in table}
        missing = [doc_id for doc_id in doc_ids if doc_id not in result]
        if missing:
            result.update(self._facade._read_vectors_locked(self.space_id, tuple(missing)))
        return {doc_id: result.get(doc_id, EMPTY_VECTOR) for doc_id in doc_ids}

    def read_update(self, doc_id: str, since: bytes) -> tuple[bytes, bytes] | None:
        return self._facade._read_update_locked(self.space_id, doc_id, since)

    def pending_content(self, limit: int) -> tuple[str, ...]:
        pending, repairs = self._facade._pending_content_locked(self.space_id, limit)
        if repairs:
            try:
                self._facade.repair_frontiers(self.space_id, repairs)
            except OrgFsError as exc:
                self._facade._log(
                    "warn", "orgfs.frontier.repair-deferred", spaceId=self.space_id, code=exc.code
                )
        return pending

    def apply_remote(
        self, doc_id: str, update: bytes, expected_vector: bytes, peer: str
    ) -> object:
        try:
            return self._facade.apply_remote(self.space_id, doc_id, update, expected_vector, peer)
        except OrgFsError as exc:
            if exc.code == "resource-exhausted":
                return Pending("dependency")
            raise

    def requester_allowed(self, author: str) -> bool:
        space = self._facade._existing_space(self.space_id)
        if space is None:
            return False
        return author in space.members

    def requester_removed(self, author: str) -> bool:
        space = self._facade._existing_space(self.space_id)
        if space is None:
            return False
        return author in space.removed_members and author not in space.members

    def _blob_projection(self) -> tuple[_Space, DocRegistry] | None:
        """Find the loaded space and usable registry under the facade lock."""

        facade, space_id = self._facade, self.space_id
        space = facade._spaces.get(space_id)
        registry = facade._registries.get(space_id)
        if (
            space is None or registry is None or registry.broken or registry.suspect
            or space_id in facade._joining
            or space_id in facade._beginning_joins
            or space_id in facade._detached_spaces
            or space_id in facade._refused_spaces
        ):
            return None
        return space, registry

    def blob_node_snapshot(self, digest: str, *, allow_cached_hit: bool = False) -> tuple[bool, object]:
        """Read node membership without waiting. Only an indexed hit may skip the space lock."""

        facade, space_id = self._facade, self.space_id
        if not facade._lock.acquire(blocking=False):
            raise QueryRefused("busy", "the space's nodes are busy")
        try:
            lock = facade._space_locks.get(space_id)
            if allow_cached_hit and lock is not None:
                projection = self._blob_projection()
                if projection is not None:
                    space, registry = projection
                    index = registry.doc_index
                    if (
                        index is not None and index.nodes is space.nodes and index.committed_root
                        and index.has_blob(digest) and index is registry.doc_index
                        and not registry.broken and not registry.suspect
                    ):
                        return True, registry.vectors
        finally:
            facade._lock.release()
        if lock is None:
            raise QueryRefused("unavailable", "the space's nodes are unavailable")
        if not lock.acquire(blocking=False):
            raise QueryRefused("busy", "the space's nodes are busy")
        try:
            if not facade._lock.acquire(blocking=False):
                raise QueryRefused("busy", "the space's nodes are busy")
            try:
                projection = (
                    self._blob_projection() if facade._space_locks.get(space_id) is lock else None
                )
            finally:
                facade._lock.release()
            if projection is None:
                raise QueryRefused("unavailable", "the space's nodes are unavailable")
            space, registry = projection
            if not facade._has_committed_tree_root(space):
                raise QueryRefused("unavailable", "the space's nodes are unavailable")
            return facade._bound_index(space, registry).has_blob(digest), registry.vectors
        finally:
            lock.release()

    def supplier_allowed(self, node: str) -> bool:
        return bool(self._node_gate(node))

    def local_member(self) -> bool:
        space = self._facade._existing_space(self.space_id)
        return space is not None and self._facade.author in space.members

    def local_generation(self) -> int:
        return self._facade._registry(self.space_id).generation


__all__ = [
    "AdmissionViewOf",
    "SpaceSyncHost",
    "StateDispatch",
    "state_command",
]
