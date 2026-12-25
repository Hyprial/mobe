# Creation commits metadata, membership and the tree root as one batch (§9 R7).
# A saved creation remains available for explicit-ID retry even if its reply fails.
# Loading materializes only the catalog. Document bodies start unverified (§9 R4).
# Joins remain hidden until confirmation, and abandoned joins retire off turn (§9 R5).
"""Spaces, members and status of the state host."""

from __future__ import annotations

from datetime import datetime, timezone
from collections.abc import Iterator
from contextlib import contextmanager
import random
import threading
import time
import uuid
from typing import Any, Callable, Mapping

from pycrdt import Map

from mobe.kernel import ORGFS_CONTENT_PENDING, ipc_errors

from mobe.core.edge.adapters.storage.replicated_spaces.api import (
    OWNER_HOME_KIND,
    OWNER_HOME_NAME,
    MemberInfo,
    MemberMode,
    NodeRef,
    OrgFsError,
    SpaceInfo,
    SpaceStatus,
    require_space_owner,
)
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.host import (
    AdmissionViewOf,
    SpaceSyncHost,
    state_command,
)
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import DocRegistry, MemoryStores, SealedContents, probe_creation_state
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _AbandonedJoin, _ContentDocument, _Node, _Space, _SpaceStateFailure, _facade_locked, _node_uri, unknown_outcome
from mobe.core.edge.adapters.storage.replicated_spaces.membership import (
    LocalWrite,
    ProtectionPolicy,
    check_local_write,
    document_authors,
    mark_member_removed,
    put_member,
    read_member_rows,
    read_space,
    read_space_info,
    readded_at,
    vector_covers,
    write_space,
)
from mobe.core.edge.adapters.storage.replicated_spaces.membership.snapshot import (
    InvalidAdmissionRecord,
    member_snapshot,
)
from mobe.core.edge.adapters.storage.replicated_spaces.state import (
    MIGRATION_GUIDE, FileStateStore, StateStore, UndecodableUpdate,
)
from mobe.core.edge.adapters.storage.replicated_spaces.storage.vocabulary import StoreError
from mobe.core.runtime.ports import SpaceMember, SpaceMembersSnapshot
from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import REFUSED_PURGE_REASONS
from mobe.error.codes import ORGFS_LAYOUT_UNSUPPORTED, SUBMIT_OUTCOME_UNKNOWN

_LEGACY_LAYOUT_REASONS = ("legacy-journal", "legacy-tree-checkpoint")


def timestamp() -> str:
    """Microsecond ISO-8601 UTC timestamp ending in ``Z``."""

    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _gate_rejections(sync: object) -> int:
    """Broadcasts the attached sync's receive gate refused (F6, R3-2)."""

    value = getattr(sync, "rejected_updates", 0)
    return value if type(value) is int and value > 0 else 0


class StateSpaces:
    """Space creation and loading, members, authors and status of ``LocalOrgFs``."""

    _store_factory: Callable[[str, bool], StateStore]
    _store_discard: Callable[[str], None] | None
    _prepare_create_store: Callable[[str, bool], None] | None
    _open_create_preview: Callable[[str], StateStore | None] | None
    _close_unloaded_store: Callable[[StateStore], None]
    _create_guard: Callable[[str, SpaceInfo | None, Callable[[str], str] | None], None] | None

    def _new_space(self, info: SpaceInfo, registry: DocRegistry) -> _Space:
        space = _Space(
            info,
            "tree",
            registry.tree,
            registry.meta,
            {},
            SealedContents(),
            {},
            set(),
        )
        registry.on_meta = lambda doc: setattr(space, "meta", doc)
        return space

    @_facade_locked
    def create_space(self, name: str, *, space_id: str | None = None) -> SpaceInfo:
        if not isinstance(name, str) or not name.strip():
            raise OrgFsError("invalid-argument", {"message": "space name is required"})
        explicit_id = space_id is not None
        if space_id is None:
            space_id = str(uuid.uuid4())
        else:
            if not isinstance(space_id, str):
                raise OrgFsError("invalid-argument", {"message": "space_id must be a valid UUID"})
            try:
                space_id = str(uuid.UUID(space_id))
            except ValueError as error:
                raise OrgFsError(
                    "invalid-argument", {"message": "space_id must be a valid UUID"}
                ) from error
            if self._create_guard is not None:
                self._create_guard(space_id, None, None)
        existing = self._existing_space(space_id)
        if space_id in self._beginning_joins or space_id in self._joining or (existing is not None and not explicit_id):
            raise OrgFsError("already-exists", {"spaceId": space_id})
        if existing is not None:
            self._check_created_space(name, existing.info, self._registry(space_id))
            if self._prepare_create_store is not None:
                self._prepare_create_store(space_id, False)
            return existing.info
        with self._lock:
            pending_abandon = space_id in self._pending_abandons
        if pending_abandon:
            self._nudge_pending_abandon(space_id)
            raise OrgFsError(
                "unavailable",
                {"spaceId": space_id, "message": "previous join cleanup is still in progress"},
            )
        incomplete = False
        prior = None
        try:
            store = self._open_existing_creation(space_id)
            if store is not None:
                try:
                    incomplete, prior = probe_creation_state(store)
                    if prior is not None:
                        if not explicit_id:
                            raise OrgFsError("already-exists", {"spaceId": space_id})
                        preview = DocRegistry(space_id, store, capacity=self._content_capacity)
                        self._check_created_space(name, prior, preview, from_preview=True)
                finally:
                    self._close_unloaded_store(store)
            if self._prepare_create_store is not None:
                self._prepare_create_store(space_id, False)
            if prior is not None:
                return self.load_space(space_id)
        except UndecodableUpdate as error:
            raise OrgFsError(
                "unavailable",
                {"spaceId": space_id, "reason": "undecodable-update", "message": "cannot decode a stored update"},
            ) from error
        except StoreError as error:
            if error.code != ipc_errors.ORGFS_LAYOUT_UNSUPPORTED:
                raise
            raise OrgFsError(ORGFS_LAYOUT_UNSUPPORTED, {**error.details, "message": error.message}) from error
        except InvalidAdmissionRecord as error:
            raise OrgFsError("unavailable", {"spaceId": space_id, "reason": "invalid-admission-record"}) from error
        except ValueError as error:
            raise OrgFsError(ORGFS_LAYOUT_UNSUPPORTED, {"spaceId": space_id, "reason": "corrupt-file"}) from error
        except PermissionError as error:
            raise OrgFsError("unavailable", {"spaceId": space_id, "reason": "space-unreadable"}) from error
        self._raise_space_refusal(space_id)
        room = self.space_room
        if room is not None:
            room.reserve_space_room(space_id)
        try:
            if incomplete:
                if self._store_discard is None:
                    raise OrgFsError("unavailable", {"spaceId": space_id, "message": "incomplete space cannot be cleared"})
                self._store_discard(space_id)
            if self._prepare_create_store is not None:
                self._prepare_create_store(space_id, True)
            store = self._store_factory(space_id, True)
            registry = DocRegistry(space_id, store, capacity=self._content_capacity)
            return self._write_new_space(space_id, name, registry, explicit_id)
        except BaseException:
            if room is not None:
                room.release_space_room(space_id)
            raise

    def _open_existing_creation(self, space_id: str) -> StateStore | None:
        if self._open_create_preview is not None:
            return self._open_create_preview(space_id)
        try:
            return self._store_factory(space_id, False)
        except FileNotFoundError:
            return None
        except OrgFsError as error:
            if error.code != "unknown-space":
                raise
            return None

    def _check_created_space(
        self, name: str, info: SpaceInfo, registry: DocRegistry, *, from_preview: bool = False,
    ) -> None:
        space_id = info.space_id
        if info.name != name or info.owner != self.author:
            raise OrgFsError("already-exists", {"spaceId": space_id})
        if from_preview:
            registry.load_directory(repair_tail=False)
        root = registry.tree.row("root")
        if root is None:
            raise OrgFsError(ORGFS_CONTENT_PENDING, {"spaceId": space_id, "node": "id:root"})
        if root.get("deleted") or root.get("kind") != "dir":
            raise OrgFsError("unknown-space", {"spaceId": space_id})
        if self._create_guard is not None:
            read_preview = None
            if from_preview:
                def read_preview(path: str) -> str:
                    return self._read_create_preview_text(info, registry, path)
            self._create_guard(space_id, info, read_preview)

    def _read_create_preview_text(self, info: SpaceInfo, registry: DocRegistry, path: str) -> str:
        space = self._new_space(info, registry)
        self._sync_nodes(space, registry)
        self._refresh_members(space)
        item = self._one_in_projection(space, path)
        if item.kind != "doc" or not item.doc_id:
            raise OrgFsError("invalid-argument", {"message": "not a text document"})
        store = registry.store
        update = store.preview_content(item.doc_id) if isinstance(store, FileStateStore) else store.load(item.doc_id)
        return self._read_preview_content(info.space_id, path, item, update)

    @staticmethod
    def _read_preview_content(space_id: str, path: str, item: _Node, update: bytes | None) -> str:
        content = _ContentDocument(update=update)
        frontier = item.required_content_frontier
        if frontier is not None and not vector_covers(content.doc.get_state(), frontier):
            raise OrgFsError(ORGFS_CONTENT_PENDING, {"spaceId": space_id, "node": path})
        return content.value()

    def _write_new_space(self, space_id: str, name: str, registry: DocRegistry, preserve_saved: bool) -> SpaceInfo:
        created_at = timestamp()
        info = SpaceInfo(space_id, name, self.author, created_at)
        space = self._new_space(info, registry)
        root = _Node("root", None, "", "dir", modified_by=self.author)
        space.nodes["root"] = root
        space.members = {self.author: MemberInfo(space_id, self.author, "rw", self.author, created_at)}
        with self._lock:
            self._space_lock(space_id)
            self._registries[space_id] = registry
            self._spaces[space_id] = space
            self._space_generations[space_id] = self._space_generations.get(space_id, 0) + 1

        def initialize_meta() -> None:
            write_space(
                space.meta, space_id=space_id, name=name, owner=self.author, created_at=created_at
            )
            put_member(space.meta, self.author, mode="rw", added_by=self.author, added_at=created_at)

        def initialize_tree() -> None:
            self._record_row(space, root)

        try:
            self._commit_many(space, (("meta", initialize_meta), ("tree", initialize_tree)))
        except Exception as error:
            with self._lock:
                self._spaces.pop(space_id, None)
                self._registries.pop(space_id, None)
            saved = self._effect_context.committed
            if saved and (preserve_saved or self._store_discard is None):
                try:
                    self._close_unloaded_store(registry.store)
                except Exception as failed:
                    self._log("error", "orgfs.space.close-failed", spaceId=space_id, error=str(failed))
                raise unknown_outcome("saved", "the new space was saved but could not be opened", spaceId=space_id) from error
            maybe_saved = saved or getattr(error, "code", None) == SUBMIT_OUTCOME_UNKNOWN
            try:
                self._close_unloaded_store(registry.store)
                if self._store_discard is not None:
                    self._store_discard(space_id)
            except Exception as failed:
                self._log("error", "orgfs.space.discard-failed", spaceId=space_id, error=str(failed))
                if maybe_saved:
                    raise unknown_outcome(
                        "unknown", "the new space may or may not exist", spaceId=space_id
                    ) from failed
            if self._store_discard is None or not maybe_saved:
                raise
            self._effect_context.committed = False
            raise OrgFsError(
                "unavailable", {"spaceId": space_id, "message": "the new space could not be saved"}
            ) from error
        self._on_space_published(space_id)
        self._refresh_versions(space, ["root"])
        return info

    def spaces(self) -> tuple[SpaceInfo, ...]:
        with self._lock:
            return tuple(
                space.info
                for space_id, space in self._spaces.items()
                if space_id not in self._joining
            )

    def _local_member_modes(self, author: str) -> tuple[tuple[SpaceInfo, MemberMode], ...]:
        """Read the replaced-as-a-unit membership projections for announcements."""
        with self._lock:
            return tuple(
                (space.info, member.mode)
                for space_id, space in self._spaces.items()
                if space_id not in self._joining and (member := space.members.get(author)) is not None
            )

    def has_refused_space(self, space_id: str | None = None) -> bool:
        with self._lock:
            if space_id is not None:
                return space_id in self._refused_spaces
            return any(
                code != ipc_errors.ORGFS_LAYOUT_UNSUPPORTED
                or details.get("reason") not in _LEGACY_LAYOUT_REASONS
                for code, details in self._refused_spaces.values()
            )

    def _space(self, space_id: str) -> _Space:
        with self._lock:
            space = self._spaces.get(space_id)
            refused = self._refused_spaces.get(space_id)
        if space is not None:
            return space
        if refused is not None:
            raise OrgFsError(refused[0], dict(refused[1]))
        raise OrgFsError("unknown-space", {"spaceId": space_id})

    def _listed_space(self, space_id: str) -> _Space:
        """The space for a caller that names it by id; the join itself uses ``_space`` or ``join_reads``."""

        with self._lock:
            space = self._space(space_id)
            if space_id in self._joining and not getattr(self._join_reads, "allowed", False):
                raise OrgFsError("unavailable", {"reason": "joining", "spaceId": space_id})
            return space

    def listed_space(self, space_id: str) -> SpaceInfo:
        """One space of ``spaces()``, or the reason why it is not among them."""

        return self._listed_space(space_id).info

    @contextmanager
    def join_reads(self) -> Iterator[None]:
        """Lets the join itself read a space that is not listed yet, on this thread only."""

        before = getattr(self._join_reads, "allowed", False)
        self._join_reads.allowed = True
        try:
            yield
        finally:
            self._join_reads.allowed = before

    def _readable_space(self, space_id: str) -> _Space:
        """Projection space, refused while joining or broken."""
        space = self._listed_space(space_id)
        self._registry(space_id)
        return space

    def _raise_space_refusal(self, space_id: str, *, code: str | None = None) -> None:
        with self._lock:
            refused = self._refused_spaces.get(space_id)
        if refused is not None and (code is None or refused[0] == code):
            raise OrgFsError(refused[0], dict(refused[1]))

    def _existing_space(self, space_id: str) -> _Space | None:
        with self._lock:
            return self._spaces.get(space_id)

    def refuse_space(self, space_id: str, code: str, details: Mapping[str, object]) -> None:
        """Answer every later lookup of ``space_id`` with ``code`` (design §2.7)."""

        message = details.get("message")
        if code == ipc_errors.ORGFS_LAYOUT_UNSUPPORTED and details.get("reason") in _LEGACY_LAYOUT_REASONS:
            message = message or f"see {MIGRATION_GUIDE}"
            guidance = "restart the daemon after migration"
        elif code == ORGFS_CONTENT_PENDING:
            message = message or "local data was kept. Restore the space directory and metadata in place"
            guidance = "restart the daemon after restoring the replica"
        elif details.get("reason") == "space-discard-incomplete":
            message = message or "retirement of an unfinished space is incomplete"
            guidance = "restore access to the space directory and retry cleanup or restart the daemon"
        else:
            message = message or "space storage is unavailable"
            guidance = (
                "repair the space directory in place, or put it back, and then restart the daemon; "
                "do not remove it unless this copy is no longer needed"
            )
        if details.get("reason") in REFUSED_PURGE_REASONS:
            guidance += (
                ". To request a local purge, find the UUID with `mobe log --event orgfs.space` "
                "and use `mobe org fs purge run <uuid>`. Purge runs only if its safety checks pass. "
                "After purging, joining again may require a new invitation."
            )
        with self._lock:
            self._refused_spaces[space_id] = (code, {**details, "message": f"{message}; {guidance}"})

    @_facade_locked
    def join(self, space_id: str, *, timeout: float | None = None, tailnet_id: str | None = None) -> SpaceInfo:
        if self.mesh is None:
            with self._lock:
                joining = space_id in self._joining
            if joining:
                raise OrgFsError("unavailable", {"spaceId": space_id, "message": "join in progress"})
            existing = self._existing_space(space_id)
            if existing is not None:
                return existing.info
            raise OrgFsError("no-holder-online")
        limits = {key: value for key, value in (("timeout", timeout), ("tailnet_id", tailnet_id)) if value is not None}
        info = self.mesh.join(space_id, **limits)
        if not isinstance(info, SpaceInfo):
            raise OrgFsError(
                "invalid-argument", {"message": "mesh returned invalid space info"}
            )
        return info

    def begin_join(self, space_id: str, *, abandon_wait_timeout: float | None = None, open_kept_store: Callable[[str], StateStore] | None = None) -> None:
        """Open the temporary space a join fills (design §9 R5)."""

        wait_budget = (
            max(0.0, abandon_wait_timeout)
            if abandon_wait_timeout is not None
            else (5.0 if threading.current_thread() is threading.main_thread() else None)
        )
        deadline: float | None = None
        while True:
            with self._lock:
                if space_id in self._spaces or space_id in self._beginning_joins:
                    raise OrgFsError("already-exists", {"spaceId": space_id})
                pending_abandon = self._pending_abandons.get(space_id)
                if pending_abandon is None:
                    self._beginning_joins.add(space_id)
                    break
            self._nudge_pending_abandon(space_id)
            if wait_budget is None:
                raise OrgFsError(
                    "unavailable",
                    {"spaceId": space_id, "message": "previous join cleanup is still in progress"},
                )
            if deadline is None:
                deadline = time.monotonic() + wait_budget
            remaining = deadline - time.monotonic()
            if remaining <= 0.0 or not pending_abandon.retired.wait(remaining):
                raise OrgFsError(
                    "unavailable",
                    {"spaceId": space_id, "message": "previous join cleanup is still in progress"},
                )
            if pending_abandon.error is not None:
                if isinstance(pending_abandon.error, OrgFsError):
                    raise pending_abandon.error
                raise OrgFsError(
                    "unavailable",
                    {"spaceId": space_id, "message": "previous join cleanup failed"},
                ) from pending_abandon.error
        try:
            store = open_kept_store(space_id) if open_kept_store is not None else self._store_factory(space_id, True)
            registry = DocRegistry(space_id, store, capacity=self._content_capacity)
            try:
                registry.load_directory(kept_join=open_kept_store is not None)
                space = self._new_space(SpaceInfo(space_id, "", "", ""), registry)
                self._sync_nodes(space, registry)
                self._refresh_members(space)
            except Exception:
                self._close_unloaded_store(store)
                raise
            with self._lock:
                self._space_lock(space_id)
                self._detached_spaces.discard(space_id)
                self._joining.add(space_id)
                self._registries[space_id] = registry
                self._spaces[space_id] = space
                self._space_generations[space_id] = self._space_generations.get(space_id, 0) + 1
                self._beginning_joins.discard(space_id)
        except BaseException:
            with self._lock:
                self._beginning_joins.discard(space_id)
            raise

    def _adopt_space_root(self, space: _Space) -> None:
        """Take name and owner of a joining space from its meta."""

        with self._lock:
            joining = space.info.space_id in self._joining
        if not joining:
            return
        raw = read_space(space.meta)
        owner = raw.get("owner")
        if isinstance(owner, str) and owner:
            space.info = SpaceInfo(
                space.info.space_id,
                str(raw.get("name", space.info.space_id)),
                owner,
                str(raw.get("createdAt", "")),
            )

    def complete_join(
        self, space_id: str, *, confirm: Callable[[], None] | None = None
    ) -> SpaceInfo:
        """Unhide a joined space once its meta names an owner and this node's member.

        ``confirm`` runs after the checks and before the space is listed; if it
        raises, the space stays hidden (package F8b).
        """

        with self._space_lock(space_id):
            space = self._space(space_id)
            registry = self._registry(space_id)
            self._adopt_space_root(space)
            if not space.info.owner:
                raise OrgFsError(
                    "no-holder-online", {"spaceId": space_id, "reason": "meta-incomplete"}
                )
            if self.author not in space.members:
                raise OrgFsError(
                    "not-a-member", {"spaceId": space_id, "reason": "not-invited"}
                )
            for node in space.nodes.values():
                if (
                    node.kind == "doc"
                    and node.doc_id
                    and node.doc_id not in registry.pending
                    and registry.loaded(node.doc_id) is None
                ):
                    registry.mark(node.doc_id, None)
            self._refresh_versions(space, list(space.nodes))
            with self._lock:
                if self._spaces.get(space_id) is not space or space_id not in self._joining:
                    raise OrgFsError("unknown-space", {"spaceId": space_id})
                self._completing_joins.add(space_id)
            try:
                registry.commit_kept_join_meta()
                if confirm is not None:
                    confirm()
                registry.kept_join_meta = None
                with self._lock:
                    if self._spaces.get(space_id) is not space or space_id not in self._joining:
                        raise OrgFsError("unknown-space", {"spaceId": space_id})
                    self._joining.discard(space_id)
                    self._on_space_published(space_id)
                    if self._has_committed_tree_root(space):
                        self._refused_spaces.pop(space_id, None)
            finally:
                with self._lock:
                    self._completing_joins.discard(space_id)
        if self._on_space_ready is not None:
            self._on_space_ready()
        return space.info

    def abandon_join(self, space_id: str, timeout: float = 5.0, *, preserve_store: bool = False) -> bool:
        """Drop a temporary space, retaining storage when requested (design §9 R5).

        Detaches the joining space immediately without blocking the caller's
        turn and atomically reserves ``_pending_abandons`` before releasing
        ``_lock`` so no replacement can start before store discard finishes.
        When a space-state owner exists, owner drain, ``EffectLane.close``,
        ``ActorCell.stop``, store close and store discard run off-turn.
        """

        deferred_items: list[tuple[Any, Any]] = []
        with self._lock:
            if space_id not in self._joining or space_id in self._completing_joins:
                return False
            generation = self._space_generations.get(space_id, 0)
            owner = self._space_state_owners.pop(space_id, None)
            registry = self._registries.pop(space_id, None)
            abandon = _AbandonedJoin(
                operation_id=uuid.uuid4().hex,
                space_id=space_id,
                generation=generation,
                owner=owner,
                registry=registry,
                deadline=time.monotonic() + max(0.0, timeout), preserve_store=preserve_store,
            )
            self._pending_abandons[space_id] = abandon
            if owner is not None:
                self._retiring_abandons.append(abandon)
                owner.abandoned = True
                for command in owner.deferred:
                    owner.commands.pop(command.operation_id, None)
                    waiter = owner.waiters.pop(command.operation_id, None)
                    deferred_items.append((command, waiter))
                owner.deferred.clear()
            else:
                abandon.scheduled = True
            self._joining.discard(space_id)
            self._spaces.pop(space_id, None)
            self._syncs.pop(space_id, None)
            self._events.pop(space_id, None)
            self._publish_queues.pop(space_id, None)
        for command, waiter in deferred_items:
            self._cancel_command_effect(command)
            if waiter is not None:
                waiter.error = _SpaceStateFailure(
                    "OrgFsError", "unavailable", "orgspace is closing", ()
                )
                waiter.done.set()
        if owner is not None:
            owner.effects.stop()
            return self._submit_abandon_request(abandon)
        try:
            if registry is not None:
                try:
                    self._close_unloaded_store(registry.store)
                except Exception:
                    pass
            if not preserve_store and self._store_discard is not None:
                self._store_discard(space_id)
            abandon.stopped = True
            abandon.discarded = True
        except Exception as exc:
            abandon.stopped = True
            abandon.error = exc
            raise
        finally:
            with self._lock:
                abandon.scheduled = False
                self._retire_pending_abandon_locked(abandon)
                abandon.done.set()
        return True

    def load_space(self, space_id: str) -> SpaceInfo:
        info = self._load_space(space_id)
        if self._on_space_ready is not None:
            self._on_space_ready()
        return info

    @_facade_locked
    def _load_space(self, space_id: str) -> SpaceInfo:
        existing = self._existing_space(space_id)
        if existing is not None:
            return existing.info
        with self._lock:
            pending_abandon = space_id in self._pending_abandons
        if pending_abandon:
            self._nudge_pending_abandon(space_id)
            raise OrgFsError(
                "unavailable",
                {"spaceId": space_id, "message": "previous join cleanup is still in progress"},
            )
        if self._before_space_load is not None:
            self._before_space_load(space_id)
        store = None
        try:
            try:
                store = self._store_factory(space_id, False)
                registry = DocRegistry(space_id, store, capacity=self._content_capacity)
                registry.load_directory(repair_tail=False)
            except UndecodableUpdate as error:
                raise OrgFsError(
                    "unavailable",
                    {"spaceId": space_id, "reason": "undecodable-update", "message": "cannot decode a stored update"},
                ) from error
            except InvalidAdmissionRecord as error:
                raise OrgFsError(
                    "unavailable",
                    {"spaceId": space_id, "reason": "invalid-admission-record", "message": "cannot decode the local admission record"},
                ) from error
            info = read_space_info(space_id, registry.meta)
            if info is None:
                if registry.tree.row("root") is not None or (
                    isinstance(store, FileStateStore) and (store.has_tree_payload() or store.has_document_payload())
                ):
                    raise OrgFsError(ORGFS_CONTENT_PENDING, {
                        "spaceId": space_id, "reason": "owner-metadata-missing",
                        "message": "local data was kept. Restore the metadata or join from an online holder",
                    })
                raise OrgFsError("unknown-space", {"spaceId": space_id})
            space = self._new_space(info, registry)
            with self._lock:
                self._registries[space_id] = registry
            self._rematerialize(space)
            for node in space.nodes.values():
                if node.kind == "doc" and node.doc_id:
                    registry.mark(node.doc_id, None)
            if not self._has_committed_tree_root(space):
                self._raise_space_refusal(space_id)
            if isinstance(store, FileStateStore):
                store.repair_catalog_tails()
            with self._lock:
                self._space_generations[space_id] = self._space_generations.get(space_id, 0) + 1
                self._spaces[space_id] = space
                self._on_space_published(space_id)
                self._refused_spaces.pop(space_id, None)
            deleted = [node.doc_id for node in space.nodes.values() if node.deleted and node.doc_id]
            registry.deleted_docs = dict.fromkeys(random.sample(deleted, len(deleted)))
            self._maybe_compact(space, registry, [])
            return info
        except BaseException:
            with self._lock:
                self._spaces.pop(space_id, None)
                self._registries.pop(space_id, None)
            if store is not None:
                self._close_unloaded_store(store)
            raise

    def _refresh_members(self, space: _Space) -> None:
        rows = read_member_rows(space.meta)
        space_id = space.info.space_id
        space.members = {
            user: MemberInfo(space_id, user, row.mode, row.added_by, row.added_at)
            for user, row in sorted(rows.items())
            if row.is_member
        }
        space.removed_members = {user for user, row in rows.items() if not row.is_member}

    def _owner_invite_space(self, space_id: str, user: str, mode: MemberMode) -> _Space:
        space = self._listed_space(space_id)
        require_space_owner(self.author, space.info)
        if mode not in ("ro", "rw") or not isinstance(user, str) or not user:
            raise OrgFsError("invalid-argument")
        if self.space_meta(space_id).get("kind") == OWNER_HOME_KIND and user != space.info.owner:
            raise OrgFsError("invalid-argument", {"message": "owner home admits only its owner"})
        return space

    @_facade_locked
    def invite(self, space_id: str, user: str, mode: MemberMode = "rw") -> MemberInfo:
        space = self._owner_invite_space(space_id, user, mode)
        written: list[Any] = []

        def operation() -> None:
            written.append(
                put_member(space.meta, user, mode=mode, added_by=self.author, added_at=timestamp())
            )

        self._commit(space, "meta", operation)
        row = written[0]
        return MemberInfo(space_id, user, row.mode, row.added_by, row.added_at)

    @state_command
    def invite_if_member_row(
        self, space_id: str, user: str, mode: MemberMode, *, expected: SpaceMember | None, added_at: str,
    ) -> SpaceMember:
        """Compare the target's committed row and write an exact new membership generation."""
        space = self._owner_invite_space(space_id, user, mode)
        try:
            proposed = datetime.fromisoformat(added_at.replace("Z", "+00:00"))
        except ValueError as error:
            raise OrgFsError("invalid-argument", {"reason": "invalid-added-at"}) from error
        if proposed.utcoffset() is None or (expected is not None and expected.principal != user):
            raise OrgFsError("invalid-argument")

        row = read_member_rows(space.meta).get(user)
        current = None if row is None else SpaceMember(user, row.mode, row.added_by, row.added_at, row.removed_at)
        if current != expected or (row is not None and row.is_member):
            raise OrgFsError("stale-write", {"spaceId": space_id, "reason": "member-row-mismatch"})
        if row is not None:
            try:
                later = readded_at(row.added_at, added_at)
            except (ValueError, OverflowError):
                later = None
            if later != added_at:
                raise OrgFsError("stale-write", {"spaceId": space_id, "reason": "member-generation-conflict"})

        def operation() -> None:
            put_member(space.meta, user, mode=mode, added_by=self.author, added_at=added_at)

        self._commit(space, "meta", operation)
        return SpaceMember(user, mode, self.author, added_at, None)

    @state_command
    def update_space_meta(
        self, space_id: str, values: Mapping[str, object]
    ) -> Mapping[str, object]:
        """Merge owner-only application metadata into the space meta, as a space command."""

        space = self._listed_space(space_id)
        require_space_owner(self.author, space.info)
        if not isinstance(values, Mapping) or not values:
            raise OrgFsError(
                "invalid-argument", {"message": "space metadata values are required"}
            )
        if any(not isinstance(key, str) or not key for key in values):
            raise OrgFsError(
                "invalid-argument", {"message": "space metadata keys must be strings"}
            )
        if {"name", "owner", "createdAt", "spaceId"}.intersection(values):
            raise OrgFsError(
                "invalid-argument", {"message": "core space metadata is immutable"}
            )

        if "kind" in values:
            current = self.space_meta(space_id).get("kind")
            if current == OWNER_HOME_KIND and values["kind"] != current:
                raise OrgFsError("invalid-argument", {"message": "owner home kind is immutable"})
            if values["kind"] == OWNER_HOME_KIND and (
                space.info.name != OWNER_HOME_NAME or set(space.members) != {space.info.owner}
            ):
                raise OrgFsError("invalid-argument", {"message": "owner home needs a private space"})

        def operation() -> None:
            meta = space.meta.get("space", type=Map)
            for key, value in values.items():
                meta[key] = value

        self._commit(space, "meta", operation)
        return self.space_meta(space_id)

    @_facade_locked
    def remove_member(self, space_id: str, user: str, *, expected: SpaceMember | None = None) -> None:
        space = self._listed_space(space_id)
        require_space_owner(self.author, space.info)
        if user == space.info.owner or user not in space.members:
            raise OrgFsError("invalid-argument")

        if expected is not None:
            row = read_member_rows(space.meta).get(user)
            if row is None or SpaceMember(user, row.mode, row.added_by, row.added_at, row.removed_at) != expected:
                raise OrgFsError("stale-write", {"spaceId": space_id, "reason": "member-row-mismatch"})

        def operation() -> None:
            mark_member_removed(space.meta, user, removed_at=timestamp())

        self._commit(space, "meta", operation)

    @_facade_locked
    def members(self, space_id: str) -> tuple[MemberInfo, ...]:
        return tuple(sorted(self._listed_space(space_id).members.values(), key=lambda member: member.user))

    @_facade_locked
    def read_space_members(self, space_id: str) -> SpaceMembersSnapshot:
        space = self._readable_space(space_id)
        return member_snapshot(space_id, space.info.owner, space.meta)

    @_facade_locked
    def document_authors(self, space_id: str, node: NodeRef) -> tuple[str, ...]:
        """The document's author set ``__orgfs_authors__`` (design §3.3)."""

        space = self._listed_space(space_id)
        item = self._one(space, node)
        if item.kind != "doc" or item.doc_id is None:
            raise OrgFsError("invalid-argument", {"message": "not a text document"})
        return document_authors(self._content_doc(space, item.doc_id).doc)

    def document_replica(self, space_id: str, node_id: str, version: str, content: str) -> str | None:
        """Probe peer frontiers outside the space lock for a verified local document."""
        with self._space_lock(space_id):
            space = self._space(space_id)
            if space.info.owner != self.author or set(space.members) != {self.author}:
                return None
            if space.meta.get("space", type=Map).get("kind") != OWNER_HOME_KIND:
                return None
            with self._lock:
                sync = self._syncs.get(space_id)
            if sync is None:
                return None
            _, node, value = self._read_text_value(space_id, f"id:{node_id}")
            if node.version != version or value != content or not node.doc_id:
                return None
            doc_id = node.doc_id
            vectors = self._read_vectors_locked(space_id, ("meta", "tree", doc_id))
        return sync.document_replica(doc_id, vectors)

    @_facade_locked
    def status(self, space_id: str) -> SpaceStatus:
        space = self._listed_space(space_id)
        registry = self._registry(space_id)
        with self._lock:
            sync = self._syncs.get(space_id)
        observations = tuple(sync.observations()) if sync is not None and hasattr(sync, "observations") else ()
        pending = len(registry.pending) + len(registry.unverified)
        synced: bool | None = None
        if observations:
            meta = space.meta.get_state()
            tree = space.tree.doc.get_state()
            covered = any(
                vector_covers(observation.meta_vector, meta)
                and vector_covers(observation.tree_vector, tree)
                for observation in observations
            )
            behind = any(
                not (
                    vector_covers(meta, observation.meta_vector)
                    and vector_covers(tree, observation.tree_vector)
                )
                for observation in observations
            )
            synced = covered and not behind and pending == 0
        return SpaceStatus(
            space_id,
            synced,
            tuple(sorted({observation.node for observation in observations})),
            pending,
            registry.rejected_updates + _gate_rejections(sync),
        )

    @staticmethod
    def _has_committed_tree_root(space: _Space) -> bool:
        """A placeholder node is not a committed catalog root."""
        return space.tree.row("root") is not None

    def _ensure_writable(self, space: _Space) -> None:
        """Refuse a local write before it changes anything, also when no node URI can be made."""

        space_id = space.info.space_id
        if self._registry(space_id).kept_join_meta is not None:
            raise self._preview_write_refusal(space_id)
        if not self._has_committed_tree_root(space):
            raise OrgFsError(
                ORGFS_CONTENT_PENDING,
                {"spaceId": space_id, "node": "id:root", "reason": "root-row-missing"},
            )
        member = space.members.get(self.author)
        if member is None or member.mode != "rw":
            raise OrgFsError("not-a-member", {"spaceId": space_id})
        refusal = self._admission_write_refusal(space, self.author)
        if refusal is not None:
            raise OrgFsError(refusal, {"spaceId": space_id, "reason": "installed-admission"})
        _node_uri(space.info, "root")

    def _write_view(self, space: _Space) -> tuple[AdmissionViewOf, ProtectionPolicy]:
        view = AdmissionViewOf(self, space)
        snapshot = self._registry(space.info.space_id).admission_snapshot
        if snapshot is None:
            return view, ProtectionPolicy.from_view(view, path_rules=self._path_rules)
        return view, ProtectionPolicy.from_view(
            view,
            documents=snapshot.documents,
            sections=snapshot.sections,
            path_rules=self._path_rules,
        )

    def _check_row_write(self, space: _Space, node: _Node, extra_paths: tuple[str, ...] = ()) -> None:
        view, policy = self._write_view(space)
        current_path = self._path(space, node.node_id)
        paths = tuple(path for path in (current_path, *extra_paths) if path)
        if reason := policy.section_root_error(current_path, node.kind):
            raise OrgFsError("protected-path", {"path": current_path, "reason": reason})
        check_local_write(
            self.author,
            LocalWrite("tree", paths=paths, node_ids=(node.node_id,), doc_id=node.doc_id),
            view,
            policy,
        )

    def attach_sync(self, space_id: str, sync: Any) -> None:
        """Attach the space's sync: publications and observations go to it."""

        self._space(space_id)
        with self._lock:
            self._syncs[space_id] = sync

    def detach_sync(self, space_id: str) -> None:
        with self._lock:
            self._syncs.pop(space_id, None)

    def has_sync(self, space_id: str) -> bool:
        """Whether ``space_id`` currently has a sync attached."""

        with self._lock:
            return space_id in self._syncs

    def sync_host(
        self, space_id: str, node_gate: Callable[[str], bool] | None = None
    ) -> SpaceSyncHost:
        """The ``SyncHost`` of ``space_id``; ``node_gate`` defaults to allow-all."""

        self._space(space_id)
        return SpaceSyncHost(self, space_id, node_gate or (lambda _node: True))

__all__ = ["MemoryStores", "StateSpaces", "timestamp"]
