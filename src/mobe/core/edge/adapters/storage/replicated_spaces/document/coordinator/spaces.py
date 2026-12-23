# Decision record (phase D, package D1, 2026-11-25):
# - Design §3.3 / §9 R7: ``create_space`` writes the meta ``space`` root, the
#   owner's member row and the tree root row in one batch through the commit
#   helper; the doc id of the tree is always ``tree``.  A failed creation drops
#   the space and discards its store.
# - ``load_space`` opens a space from its store: meta and tree only, every
#   document row starts unverified (§2.3, §9 R4); a tree without a root row
#   gets an in-memory placeholder and local writes refuse until the row
#   arrives (§9 R7, ``content-pending``).
# - Design §3.2 / §9 R8, P0 report §8: members are written with
#   ``put_member`` / ``mark_member_removed``; removal keeps the row with
#   ``removedAt``; ``members()`` is sorted by user.  Timestamps are microsecond
#   ISO-8601 UTC so a re-add can be ordered after the previous ``addedAt``.
# - Design §3.4: local writes need a current ``rw`` member
#   (``not-a-member``) and, per written row, the protected-path rule of
#   ``membership.check_local_write``; member and meta changes are owner only.
# - Design §1.1 / §4.6: ``status`` returns the one ``api.SpaceStatus``
#   (package D4b merged the state host's own status type into it).
#   ``synced`` is ``None`` without an online holder observation, ``True`` when
#   one observation covers the local meta and tree vectors and nothing is
#   pending or unverified, else ``False``.
#   F4 ruling (design question 2, option 1): ``True`` also needs the local
#   meta and tree vectors to cover every current observation; while a holder
#   is observed ahead of the local catalog (e.g. a joined tree that has not
#   arrived) ``synced`` is ``False``.  Observations come from the
#   attached sync (``attach_sync``); D1 tests attach a fake.
#   Package F6 (R3-2): ``rejected_updates`` is the admission rejections
#   counted here plus the broadcasts the attached sync's receive gate refused
#   (its ``rejected_updates``, absent on a fake), so a removed member's pushes
#   are visible to the owner.
#   Package F7 (rulings 3 and 6): the observations are the attached sync's
#   ``observations()``, which holds only online nodes whose device owner is a
#   current member, so a removed member's node never decides ``synced``; a
#   member requester whose pull showed vectors ahead of the local ones is
#   among them until it is pulled, so ``synced`` is not ``True`` while a
#   peer is known to be ahead.  ``rejected_updates`` counts updates refused,
#   not updates missing: (1) updates this space's admission rejected
#   (``Rejected`` from ``apply_remote``, broadcast or pulled, a remembered
#   duplicate not counted again) and (2) broadcasts the sync's receive gate
#   refused because the sender's device owner is not a current member.  An
#   update that never arrived (a lost broadcast, a pull never made) or a
#   broadcast dropped by a node that is not a member itself is not counted,
#   so 0 does not mean "nothing is missing"; ``synced`` says that.
# - D2, design §9 R5: a join first opens a temporary space (``begin_join``):
#   a v3 directory, an empty registry and a placeholder root, hidden from
#   ``spaces()`` and from ``join``'s early return.  Accepted meta adopts the
#   ``space`` root at once so tree admission sees the real owner and name;
#   ``complete_join`` requires an owner and this node's own member row, then
#   unhides the space; ``abandon_join`` stops the space's command loop,
#   forgets the space and lets the store discard remove the directory; a
#   later join of the same space starts afresh.
# - D2, design §2.7: a space the runtime's startup scan refused is recorded
#   with ``refuse_space``; every lookup of it raises that error
#   (``ORGFS_LAYOUT_UNSUPPORTED`` with its ``reason``) instead of
#   ``unknown-space``.
# - Package F8 (real-node finding R5-1): with a runtime bound (``mesh``),
#   ``join`` always asks the runtime, even for a space that is already
#   listed or still joining: only the runtime knows whether the join's tail
#   (marker removal, resident sync) finished, and it serializes joins of one
#   space.  The early returns and the "join in progress" refusal remain for
#   a facade without a runtime.
# - Package F8b (review of F8, item 1): a listed space may hold local writes,
#   so it is never abandoned.  ``complete_join`` takes ``confirm``, which the
#   runtime uses to remove ``join.pending`` after the owner and member checks
#   and before the space is listed: a failure there leaves a hidden space no
#   caller could write to, and a crash after the listing finds no marker.
#   ``abandon_join`` therefore only drops a space that is still joining (the
#   F8 ``completed`` flag is gone).
# - 2026-12-13 (off-turn abandon_join): ``abandon_join`` detaches the temporary
#   space immediately without blocking in the caller's turn. When a space-state
#   owner exists, owner drain, ``EffectLane.close``, ``ActorCell.stop``, store
#   close and store discard run on the facade's off-turn abandon cleanup lane;
#   ``begin_join`` / ``create_space`` / ``load_space`` fence against a pending
#   abandon for the same ``space_id`` and bump ``_space_generations`` so a stale
#   cleanup continuation can never discard a replacement space.
"""Spaces, members and status of the state host."""

from __future__ import annotations

from datetime import datetime, timezone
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
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import DocRegistry, SealedContents
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _AbandonedJoin, _Node, _Space, _SpaceStateFailure, _facade_locked, _node_uri, unknown_outcome
from mobe.core.edge.adapters.storage.replicated_spaces.membership import (
    LocalWrite,
    ProtectionPolicy,
    check_local_write,
    document_authors,
    mark_member_removed,
    put_member,
    read_member_rows,
    read_space,
    readded_at,
    vector_covers,
    write_space,
)
from mobe.core.edge.adapters.storage.replicated_spaces.membership.snapshot import (
    AdmissionState,
    InvalidAdmissionRecord,
    encode_snapshot,
    load_snapshot,
    member_snapshot,
    write_refusal,
)
from mobe.core.edge.adapters.storage.replicated_spaces.state import (
    MIGRATION_GUIDE, MemoryBacking, MemoryStateStore, StateStore, UndecodableUpdate,
)
from mobe.core.runtime.ports import SpaceAdmissionSnapshot, SpaceMember, SpaceMembersSnapshot
from mobe.error.codes import SUBMIT_OUTCOME_UNKNOWN


_LEGACY_LAYOUT_REASONS = ("legacy-journal", "legacy-tree-checkpoint")


def timestamp() -> str:
    """Microsecond ISO-8601 UTC timestamp ending in ``Z``."""

    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _gate_rejections(sync: object) -> int:
    """Broadcasts the attached sync's receive gate refused (F6, R3-2)."""

    value = getattr(sync, "rejected_updates", 0)
    return value if type(value) is int and value > 0 else 0


class MemoryStores:
    """Default store factory: one ``MemoryStateStore`` backing per space."""

    def __init__(self) -> None:
        self.backings: dict[str, MemoryBacking] = {}

    def __call__(self, space_id: str, create: bool) -> StateStore:
        backing = self.backings.get(space_id)
        if backing is None:
            if not create:
                raise OrgFsError("unknown-space", {"spaceId": space_id})
            backing = self.backings[space_id] = MemoryBacking(space_id)
        return MemoryStateStore(space_id, backing=backing)

    def discard(self, space_id: str) -> None:
        self.backings.pop(space_id, None)


class StateSpaces:
    """Space creation and loading, members, authors and status of ``LocalOrgFs``."""

    _store_factory: Callable[[str, bool], StateStore]
    _store_discard: Callable[[str], None] | None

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
        if self._existing_space(space_id) is not None:
            raise OrgFsError("already-exists", {"spaceId": space_id})
        with self._lock:
            pending_abandon = space_id in self._pending_abandons
        if pending_abandon:
            self._nudge_pending_abandon(space_id)
            raise OrgFsError(
                "unavailable",
                {"spaceId": space_id, "message": "previous join cleanup is still in progress"},
            )
        room = self.space_room
        if room is not None:
            room.reserve_space_room(space_id)
        try:
            return self._write_new_space(space_id, name)
        except BaseException:
            if room is not None:
                room.release_space_room(space_id)
            raise

    def _write_new_space(self, space_id: str, name: str) -> SpaceInfo:
        created_at = timestamp()
        info = SpaceInfo(space_id, name, self.author, created_at)
        registry = DocRegistry(
            space_id, self._store_factory(space_id, True), capacity=self._content_capacity
        )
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
            maybe_saved = getattr(error, "code", None) == SUBMIT_OUTCOME_UNKNOWN
            try:
                registry.store.close()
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

    def _readable_space(self, space_id: str) -> _Space:
        """Projection space, refused while broken; membership and metadata keep using ``_space``."""
        space = self._space(space_id)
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
        else:
            message = message or "space storage is unavailable"
            guidance = (
                "repair the space directory in place, or put it back, and then restart the daemon; "
                "do not remove it unless this copy is no longer needed"
            )
        with self._lock:
            self._refused_spaces[space_id] = (code, {**details, "message": f"{message}; {guidance}"})

    @_facade_locked
    def join(self, space_id: str, *, timeout: float | None = None) -> SpaceInfo:
        if self.mesh is None:
            with self._lock:
                joining = space_id in self._joining
            if joining:
                raise OrgFsError("unavailable", {"spaceId": space_id, "message": "join in progress"})
            existing = self._existing_space(space_id)
            if existing is not None:
                return existing.info
            raise OrgFsError("no-holder-online")
        info = self.mesh.join(space_id) if timeout is None else self.mesh.join(space_id, timeout=timeout)
        if not isinstance(info, SpaceInfo):
            raise OrgFsError(
                "invalid-argument", {"message": "mesh returned invalid space info"}
            )
        return info

    def begin_join(self, space_id: str, *, abandon_wait_timeout: float | None = None) -> None:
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
            store = self._store_factory(space_id, True)
            registry = DocRegistry(space_id, store, capacity=self._content_capacity)
            try:
                registry.load_directory()
            except Exception:
                store.close()
                raise
            space = self._new_space(SpaceInfo(space_id, "", "", ""), registry)
            space.nodes["root"] = _Node("root", None, "", "dir")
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
            with self._lock:
                if self._spaces.get(space_id) is not space or space_id not in self._joining:
                    raise OrgFsError("unknown-space", {"spaceId": space_id})
                self._completing_joins.add(space_id)
            try:
                if confirm is not None:
                    confirm()
                with self._lock:
                    if self._spaces.get(space_id) is not space or space_id not in self._joining:
                        raise OrgFsError("unknown-space", {"spaceId": space_id})
                    self._joining.discard(space_id)
                    self._refused_spaces.pop(space_id, None)
            finally:
                with self._lock:
                    self._completing_joins.discard(space_id)
        if self._on_space_ready is not None:
            self._on_space_ready()
        return space.info

    def abandon_join(self, space_id: str, timeout: float = 5.0) -> bool:
        """Drop a temporary space and its directory (design §9 R5).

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
                deadline=time.monotonic() + max(0.0, timeout),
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
                    registry.store.close()
                except Exception:
                    pass
            if self._store_discard is not None:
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
        """Open a space from its store: meta and tree now, content on first use."""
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
                registry.load_directory()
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
            raw = read_space(registry.meta)
            owner = raw.get("owner")
            if not isinstance(owner, str) or not owner:
                raise OrgFsError("unknown-space", {"spaceId": space_id})
            info = SpaceInfo(
                space_id,
                str(raw.get("name", space_id)),
                owner,
                str(raw.get("createdAt", "")),
            )
            space = self._new_space(info, registry)
            with self._lock:
                self._registries[space_id] = registry
            self._rematerialize(space)
            for node in space.nodes.values():
                if node.kind == "doc" and node.doc_id:
                    registry.mark(node.doc_id, None)
            with self._lock:
                self._space_generations[space_id] = self._space_generations.get(space_id, 0) + 1
                self._spaces[space_id] = space
                self._refused_spaces.pop(space_id, None)
            return info
        except BaseException:
            with self._lock:
                self._spaces.pop(space_id, None)
                self._registries.pop(space_id, None)
            if store is not None:
                if self._unbind_failed_load is not None:
                    self._unbind_failed_load(space_id)
                store.close()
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
        space = self._space(space_id)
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

        space = self._space(space_id)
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
        space = self._space(space_id)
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
        return tuple(sorted(self._space(space_id).members.values(), key=lambda member: member.user))

    @_facade_locked
    def read_space_members(self, space_id: str) -> SpaceMembersSnapshot:
        space = self._space(space_id)
        self._registry(space_id)
        if space_id in self._joining:
            raise OrgFsError("unavailable", {"reason": "joining", "spaceId": space_id})
        return member_snapshot(space_id, space.info.owner, space.meta)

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

    @_facade_locked
    def document_authors(self, space_id: str, node: NodeRef) -> tuple[str, ...]:
        """The document's author set ``__orgfs_authors__`` (design §3.3)."""

        space = self._space(space_id)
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
        space = self._space(space_id)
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

        if not self._has_committed_tree_root(space):
            raise OrgFsError(
                ORGFS_CONTENT_PENDING,
                {"spaceId": space.info.space_id, "node": "id:root", "reason": "root-row-missing"},
            )
        member = space.members.get(self.author)
        if member is None or member.mode != "rw":
            raise OrgFsError("not-a-member", {"spaceId": space.info.space_id})
        refusal = self._admission_write_refusal(space, self.author)
        if refusal is not None:
            raise OrgFsError(refusal, {"spaceId": space.info.space_id, "reason": "installed-admission"})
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
