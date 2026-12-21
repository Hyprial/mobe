# Decision record (phase D, package D1, 2026-11-25):
# - Design §2.5 / §3.3: every local write of the state host goes through
#   ``_commit_many``: each ``(doc_id, operation)`` runs inside
#   ``membership.local_commit`` (one Yjs transaction, author fields, clock only
#   when the vector did not move), then one ``StateStore.commit(Batch)`` carries
#   every touched document and the permanent deletions.  ``_commit`` is the
#   one-document form; the legacy mixins call both unchanged.
# - The ``space`` root of meta is compared before and after the operation, and
#   only a changed root is stamped with ``modifiedBy`` (``space_root``), so
#   member-table commits do not rewrite the root.
# - Tree rows written by a local commit carry the local author and actor
#   directly and are also touched on the stamp, which then finds nothing to
#   rewrite; a frontier repair writes the row with its previous author
#   (design §4.2) and does not touch it.
# - Design §9 R14: no rollback snapshot.  A failed commit reloads the touched
#   documents from the store (disk is the pre-commit state when nothing was
#   applied) and rematerializes; a reload that raises (``StateStoreBroken``,
#   or any other failure) closes and reopens the store and rebuilds the
#   space from ``load()`` (design §2.5).  The error is mapped like the legacy
#   ``projection.py`` commit (``OrgFsError`` with the exception's ``code`` or
#   ``invalid-argument``).
# - Design §2.5 step 3 / plan §2.4: publication happens only after the batch
#   is durable, as a ``_Publish`` effect carrying ``(doc_id, update, vector)``
#   in the order meta, tree, content (a new file's tree row before its
#   content, design §4.2).  The effect goes to a bounded per-space queue (256,
#   oldest dropped and counted) drained by the existing network lane, one task
#   per space at a time, into the attached ``SpaceSync.publish``.
# - Design §2.5: compaction is triggered here after a commit whose document
#   ``needs_compaction``; its state comes from an export that swaps the
#   instance.  A compaction failure is logged and retried after a later commit.
# - D2: when the facade belongs to a runtime (``mesh`` is set) but the space
#   has no sync attached yet (a space just created, or opened before the
#   transport was bound), publications are still queued and the network lane
#   asks the runtime to open the space's sync (``_mesh``), as the legacy lane
#   opened the mesh.  It runs on the lane worker, never under a space lock.
# Decision record (phase D, package F3, 2026-11-25):
# - A recorded row registers its node in the registry's ``NodeIndex``
#   (``_note_node``) instead of dropping the index, and a tree commit no
#   longer drops it: every local tree change passes through ``_record_row``,
#   and a failed commit rematerializes, which drops it (F3 profile).
# Decision record (#1550 G1, design gui-polls-and-write-locks §B.5 item 5):
# - ``BatchStore`` stands in for a space's ``StateStore`` while the lane
#   worker runs a drained batch of write commands.  Each command's own
#   ``commit`` is buffered, ``load`` answers disk plus the buffered updates of
#   that document, and compaction waits until the merged batch is durable.
#   ``merged`` folds the buffered batches into one ``Batch``: one update per
#   document in first-touch order, deletes in order.  Updates are combined
#   with ``pycrdt.merge_updates``, never by applying them to an empty ``Doc``:
#   a batch holds diffs whose structs depend on earlier state, an empty Doc
#   keeps those pending and ``get_update`` drops them (found by the reopen
#   check of the multi-node batch test: tree rows lost after restart).
#   ``codec.merge`` is lossless only when its input starts with the full base,
#   as the state stores' load and compact pass it.
# - A failure inside a buffered commit (``_recover_after_failure`` under a
#   ``BatchStore``) only marks the batch poisoned and remembers the failing
#   command's documents (they hold its partial change but no buffered update);
#   the batch runner restores the real store, reloads every touched and
#   remembered document and reruns the drained
#   commands one at a time, so the reload never mixes disk with buffered state.
#   An append to a document the same batch already deleted would reorder the
#   merged batch, so it poisons the batch the same way.
# - Per batch, not per command (lead, 2026-12-21: keep in-batch work
#   minimal): ``_after_local_commit`` under a ``BatchStore`` keeps only the
#   in-memory steps later commands of the batch read (staged meta/tree,
#   coverage marks, dropped documents, member refresh) and records the local
#   updates; the vector table, the publication and compaction happen once in
#   ``_flush_batch`` after the merged batch is durable.  Only local updates
#   are published (merged per document), so a remote update applied in the
#   same batch is never echoed back to peers.
# - ``_flush_batch`` commits the merged batch once; on failure it recovers
#   every touched document like a failed single commit and returns the mapped
#   error for every caller of the batch.  ``_stored_text`` (G3, §B.5 item 6)
#   rebuilds a written document from the store alone after the durable commit
#   and returns its text only when it equals the live document.
# Decision record (#1550, critic report of 2026-12-21; lead ruling the same day):
# - The answer of a write follows the disk, not the step that failed.  When
#   ``StateStore.commit`` raises, ``_settle_failed_commit`` recovers the
#   documents and compares the batch with the reloaded store: every update
#   contained (applying it again changes nothing) and every delete gone means
#   the write happened and goes on as a success; nothing contained means the
#   ordinary failure, safe to retry; anything else, or a store that cannot be
#   reopened, is ``SUBMIT_OUTCOME_UNKNOWN``.
# - A reopened store that replayed ``batch.pending`` fsynced every document on
#   the way.  Without a replay the files were left by a failed rollback and
#   what they show may not be on disk, so each document is compacted (a new
#   fsynced state file, an emptied delta) before the comparison counts.
# - ``_commit_error``: an exception with its own code keeps it, a
#   ``ValueError``/``TypeError`` is ``invalid-argument``, and every other one
#   (``OSError``, ``StateStoreBroken``) is ``unavailable``: the disk failing
#   says nothing about the caller's arguments.
# - After an unbatched commit is durable nothing may change the answer:
#   ``_after_local_commit`` (in-memory state) and ``_settle_durable`` (vectors,
#   publication, compaction) log and recover, and ``_finish`` (change events)
#   logs.  Under a ``BatchStore`` nothing is durable yet, so the same failures
#   raise; ``BatchStore.commits`` lets the runner poison the batch when a
#   command fails after it has buffered a commit.
"""Local commit path of the state host (design §2.5, §3.3)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import (
    _ContentDocument,
    _FacadeEffectResult,
    _Node,
    _Space,
    _encode_content_frontier,
)
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import (
    PUBLISH_QUEUE_LIMIT,
    DocRegistry,
)
from mobe.core.edge.adapters.storage.replicated_spaces.membership import (
    doc_kind,
    local_commit,
    read_space,
    row_author,
    row_via,
    tree_row_wire,
)
from mobe.core.edge.adapters.storage.replicated_spaces.state import Batch
from mobe.error.codes import SUBMIT_OUTCOME_UNKNOWN
from pycrdt import Doc, merge_updates


@dataclass(frozen=True, slots=True)
class _Publish:
    space_id: str
    items: tuple[tuple[str, bytes, bytes], ...]


class BatchStore:
    """A space's ``StateStore`` while one drained batch of commands runs."""

    def __init__(self, store: Any) -> None:
        self.store = store
        self.space_id = store.space_id
        self.recovered_batch = store.recovered_batch
        self.poisoned = False
        self.commits = 0
        self._failed: list[str] = []
        self._updates: dict[str, list[bytes]] = {}
        self._deletes: list[str] = []
        self.local: dict[str, list[bytes]] = {}

    @property
    def touched(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((*self._updates, *self._deletes, *self._failed)))

    def poison(self, doc_ids: tuple[str, ...]) -> None:
        self.poisoned = True
        self._failed.extend(doc_ids)

    def load(self, doc_id: str) -> bytes | None:
        if doc_id in self._deletes:
            return None
        base = self.store.load(doc_id)
        parts = ([base] if base else []) + self._updates.get(doc_id, [])
        return merge_updates(*parts) if parts else None

    def commit(self, batch: Batch) -> None:
        if any(doc_id in self._deletes for doc_id, _update in batch.appends):
            self.poisoned = True
            raise RuntimeError("a batched command wrote a document the batch deleted")
        self.commits += 1
        for doc_id, update in batch.appends:
            self._updates.setdefault(doc_id, []).append(update)
        for doc_id in batch.deletes:
            self._updates.pop(doc_id, None)
            if doc_id not in self._deletes:
                self._deletes.append(doc_id)

    def needs_compaction(self, doc_id: str) -> bool:
        return False

    def compact(self, doc_id: str, state: bytes | None = None) -> None:
        raise RuntimeError("compaction waits for the batch to be durable")

    def close(self) -> None:
        raise RuntimeError("a batching store is never closed")

    def note_local(self, appends: tuple[tuple[str, bytes], ...]) -> None:
        for doc_id, update in appends:
            self.local.setdefault(doc_id, []).append(update)

    def local_appends(self) -> tuple[tuple[str, bytes], ...]:
        return tuple(
            (doc_id, merge_updates(*parts))
            for doc_id, parts in self.local.items()
            if doc_id not in self._deletes and parts
        )

    def merged(self) -> Batch:
        appends = tuple(
            (doc_id, merge_updates(*parts)) for doc_id, parts in self._updates.items() if parts
        )
        return Batch(appends=appends, deletes=tuple(self._deletes))


def row_value(node: _Node, batch: str | None) -> dict[str, Any]:
    """The tree row of ``node`` without author fields (``_wire_node`` shape)."""

    value: dict[str, Any] = {
        "node_id": node.node_id,
        "parent": node.parent,
        "name": node.name,
        "kind": node.kind,
        "doc_id": node.doc_id,
        "blob_hash": node.blob_hash,
        "deleted": node.deleted,
    }
    if node.kind == "blob" and node.size is not None:
        value["size"] = node.size
    if node.kind == "doc":
        if node.required_content_frontier is not None:
            value["contentFrontier"] = _encode_content_frontier(node.required_content_frontier)
        if node.ref_size is not None:
            value["refSize"] = node.ref_size
        if node.ref_sha256 is not None:
            value["refSha256"] = node.ref_sha256
    if node.deleted and batch:
        value["deletedBatch"] = batch
    return value


class StateCommit:
    """Commit coordinator mixin: the single local write path of ``LocalOrgFs``."""

    def _registry(self, space_id: str) -> DocRegistry:
        with self._lock:
            registry = self._registries.get(space_id)
        if registry is None:
            raise OrgFsError("unknown-space", {"spaceId": space_id})
        if registry.broken:
            raise OrgFsError("unavailable", {"spaceId": space_id, "message": "state store is broken"})
        return registry

    def _commit(
        self,
        space: _Space,
        doc_id: str,
        operation: Callable[[], None],
        *,
        broadcast: bool = True,
    ) -> None:
        self._commit_many(space, ((doc_id, operation),))

    def _commit_many(
        self,
        space: _Space,
        operations: Iterable[tuple[str, Callable[[], None]]],
        *,
        deletes: tuple[str, ...] = (),
    ) -> None:
        if not hasattr(self._effect_context, "pending"):
            with self._post_commit_scope(space.info.space_id):
                return self._commit_many(space, operations, deletes=deletes)
        items = tuple(operations)
        if not items and not deletes:
            return None
        registry = self._registry(space.info.space_id)
        order = tuple(dict.fromkeys(doc_id for doc_id, _operation in items))
        try:
            documents = {doc_id: registry.document(doc_id) for doc_id in order}
            befores = {doc_id: documents[doc_id].get_state() for doc_id in order}
            for doc_id, operation in items:
                self._run_stamped(registry, doc_id, documents[doc_id], operation)
            appends = tuple(
                (doc_id, documents[doc_id].get_update(befores[doc_id])) for doc_id in order
            )
            batch = Batch(appends=appends, deletes=tuple(deletes))
            if isinstance(registry.store, BatchStore):
                registry.store.commit(batch)
        except Exception as exc:
            registry.stamps.clear()
            self._recover_after_failure(space, registry, order)
            raise self._commit_error(exc) from exc
        if isinstance(registry.store, BatchStore):
            self._after_local_commit(space, registry, appends, batch.deletes)
            return None
        failure = self._commit_durably(space, registry, batch)
        if failure is not None:
            raise failure
        self._effect_context.committed = True
        try:
            self._after_local_commit(space, registry, appends, batch.deletes)
        except BaseException as exc:
            self._log_after_commit(space, "bookkeeping", exc)
            self._rebuild_after_commit(space, registry, order, batch.deletes)
        self._settle_durable(space, registry, batch, appends)
        return None

    def _commit_durably(
        self, space: _Space, registry: DocRegistry, batch: Batch
    ) -> OrgFsError | None:
        """Commit ``batch``; None when it is on disk, else the callers' error."""

        try:
            registry.store.commit(batch)
        except BaseException as exc:
            self._absorb(exc)
            registry.stamps.clear()
            stored = self._settle_failed_commit(space, registry, batch)
            self._log(
                "warn", "orgfs.state.commit-failed",
                spaceId=space.info.space_id, error=str(exc) or type(exc).__name__,
                outcome={True: "stored", False: "absent", None: "unknown"}[stored],
            )
            if stored is None:
                failure = OrgFsError(SUBMIT_OUTCOME_UNKNOWN, {
                    "spaceId": space.info.space_id, "commitState": "unknown",
                    "message": "the write may or may not be saved; read it back before writing again",
                })
            elif stored:
                return None
            else:
                failure = self._commit_error(exc)
            failure.__cause__ = exc
            return failure
        return None

    def _settle_failed_commit(
        self, space: _Space, registry: DocRegistry, batch: Batch
    ) -> bool | None:
        """Whether a commit that raised is on disk; None when that is not decidable."""

        doc_ids = tuple(dict.fromkeys((*(doc_id for doc_id, _update in batch.appends), *batch.deletes)))
        before = registry.store
        registry.snapshots = {}
        try:
            self._recover_after_failure(space, registry, doc_ids)
            if registry.broken:
                return None
            if registry.store is not before and not registry.store.recovered_batch:
                for doc_id in doc_ids:
                    registry.store.compact(doc_id)
            found = {self._contains(registry.store, doc_id, update) for doc_id, update in batch.appends}
            found.update(registry.store.load(doc_id) is None for doc_id in batch.deletes)
        except BaseException as exc:
            registry.broken = True
            self._log_after_commit(space, "verification", exc)
            return None
        return found.pop() if len(found) == 1 else None

    @staticmethod
    def _contains(store: Any, doc_id: str, update: bytes) -> bool:
        stored = Doc()
        state = store.load(doc_id)
        if state:
            stored.apply_update(state)
        before = stored.get_update()
        stored.apply_update(update)
        return stored.get_update() == before

    def _rebuild_after_commit(
        self, space: _Space, registry: DocRegistry, doc_ids: tuple[str, ...], deletes: tuple[str, ...]
    ) -> None:
        registry.snapshots = {}
        try:
            self._recover_after_failure(space, registry, doc_ids)
            for doc_id in deletes:
                registry.drop(doc_id)
            registry.forget_vectors(list(deletes))
        except BaseException as error:
            registry.broken = True
            self._log_after_commit(space, "recovery", error)

    def _run_stamped(
        self, registry: DocRegistry, doc_id: str, document: Any, operation: Callable[[], None]
    ) -> None:
        kind = doc_kind(doc_id)
        root_before = read_space(document) if kind == "meta" else None
        with local_commit(document, kind, self.author, via=self.actor) as stamp:
            registry.stamps[doc_id] = stamp
            try:
                operation()
            finally:
                registry.stamps.pop(doc_id, None)
            if kind == "meta" and read_space(document) != root_before:
                stamp.space_root = True

    @staticmethod
    def _commit_error(exc: BaseException) -> OrgFsError:
        if isinstance(exc, OrgFsError):
            return exc
        invalid = isinstance(exc, (ValueError, TypeError))
        code = getattr(exc, "code", "invalid-argument" if invalid else "unavailable")
        details = dict(getattr(exc, "details", {}) or {})
        details.setdefault("message", str(exc))
        return OrgFsError(str(code), details)

    def _record_row(
        self,
        space: _Space,
        node: _Node,
        *,
        stamp: bool = True,
        extra_paths: tuple[str, ...] = (),
    ) -> None:
        """Hook: write ``node``'s row; a stamped write carries the local author."""

        registry = self._registry(space.info.space_id)
        batch = registry.batches.get(node.node_id) if node.deleted else None
        value = row_value(node, batch)
        if stamp:
            self._check_row_write(space, node, extra_paths)
            wire = tree_row_wire(value, author=self.author, via=self.actor or None)
            current = registry.stamps.get("tree")
            if current is None:
                raise RuntimeError("tree rows are written only inside a tree commit")
            current.touch(node.node_id)
            node.modified_by = self.author
            node.modified_via = self.actor
        else:
            existing = space.tree.row(node.node_id) or {}
            wire = tree_row_wire(value, author=row_author(existing), via=row_via(existing))
        space.tree.nodes[node.node_id] = wire
        self._note_node(space, node)

    def _write_tree(
        self,
        space: _Space,
        operation: Callable[[], None],
        affected: Iterable[str],
        changed: str,
        *,
        old_paths: Mapping[str, str | None] | None = None,
        move: tuple[_Node, str, str | None] | None = None,
        broadcast: bool = True,
    ) -> None:
        affected = tuple(affected)

        def apply() -> None:
            operation()
            if move is not None:
                node, name, old_parent = move
                with self._lock:
                    self._clock += 1
                    clock = self._clock
                space.tree.record_move(
                    node,
                    timestamp=clock,
                    peer=self.node_id,
                    old_parent=old_parent,
                    new_parent=node.parent,
                    name=name,
                )
                previous = tuple(path for path in (old_paths or {}).values() if path)
                self._record_row(space, node, extra_paths=previous)
            else:
                for node_id in affected:
                    self._record_row(space, space.nodes[node_id])

        self._commit(space, "tree", apply)
        self._finish(space, affected, changed, old_paths=old_paths)

    def _open_batch_store(self, space_id: str) -> tuple[DocRegistry, BatchStore] | None:
        with self._lock:
            registry = self._registries.get(space_id)
        if registry is None or registry.broken or isinstance(registry.store, BatchStore):
            return None
        buffer = BatchStore(registry.store)
        registry.store = buffer
        return registry, buffer

    def _close_batch_store(self, registry: DocRegistry, buffer: BatchStore) -> None:
        if registry.store is buffer:
            registry.store = buffer.store

    def _flush_batch(
        self, space: _Space, registry: DocRegistry, buffer: BatchStore
    ) -> OrgFsError | None:
        batch = buffer.merged()
        if batch.appends or batch.deletes:
            failure = self._commit_durably(space, registry, batch)
            if failure is not None:
                return failure
        self._settle_durable(space, registry, batch, buffer.local_appends())
        return None

    def _settle_durable(
        self, space: _Space, registry: DocRegistry, batch: Batch,
        published: tuple[tuple[str, bytes], ...],
    ) -> None:
        """Vectors, publication and compaction of a durable commit; never raises."""

        doc_ids = [doc_id for doc_id, _update in batch.appends]
        try:
            registry.refresh_vectors(doc_ids)
            registry.forget_vectors(list(batch.deletes))
        except BaseException as exc:
            self._log_after_commit(space, "vectors", exc)
            self._rebuild_after_commit(space, registry, tuple(doc_ids), batch.deletes)
        try:
            self._defer_publication(space, registry, published)
            self._maybe_compact(registry, doc_ids)
        except BaseException as exc:
            self._log_after_commit(space, "publication", exc)

    def _finish(self, space: _Space, affected: Iterable[str], changed: str, **options: Any) -> None:
        try:
            super()._finish(space, affected, changed, **options)
        except BaseException as exc:
            with self._lock:
                registry = self._registries.get(space.info.space_id)
            if registry is not None and isinstance(registry.store, BatchStore):
                raise
            self._log_after_commit(space, "events", exc)

    def _log_after_commit(self, space: _Space, step: str, error: BaseException) -> None:
        self._absorb(error)
        self._log(
            "error", "orgfs.state.after-commit-failed",
            spaceId=space.info.space_id, step=step, error=str(error) or type(error).__name__,
        )

    def _stored_text(self, registry: DocRegistry, doc_id: str) -> str | None:
        try:
            stored = _ContentDocument(
                client_id=registry.client_id, update=registry.store.load(doc_id)
            ).value()
            live = registry.content(doc_id).value()
        except BaseException as exc:
            self._absorb(exc)
            return None
        return stored if stored == live else None

    def _recover_after_failure(
        self, space: _Space, registry: DocRegistry, doc_ids: tuple[str, ...]
    ) -> None:
        if isinstance(registry.store, BatchStore):
            registry.store.poison(doc_ids)
            return
        try:
            registry.reload(doc_ids)
        except Exception:
            self._reopen_after_broken(space)
            return
        self._rematerialize(space)

    def _reopen_after_broken(self, space: _Space) -> None:
        """Design §2.5: drop every instance, reopen the store, rebuild from ``load()``."""

        space_id = space.info.space_id
        with self._lock:
            registry = self._registries.get(space_id)
        if registry is None:
            return
        try:
            registry.store.close()
        except Exception as exc:
            self._log("warn", "orgfs.state.close-failed", spaceId=space_id, error=str(exc))
        try:
            registry.reset(self._store_factory(space_id, False))
        except Exception as exc:
            registry.broken = True
            self._log("error", "orgfs.state.reopen-failed", spaceId=space_id, error=str(exc))
            return
        self._log("warn", "orgfs.state.reopened", spaceId=space_id)
        self._rematerialize(space)
        for node in space.nodes.values():
            if node.kind == "doc" and node.doc_id:
                registry.mark(node.doc_id, None)

    def _after_local_commit(
        self,
        space: _Space,
        registry: DocRegistry,
        appends: tuple[tuple[str, bytes], ...],
        deletes: tuple[str, ...],
    ) -> None:
        batching = registry.store if isinstance(registry.store, BatchStore) else None
        registry.generation += 1
        doc_ids = [doc_id for doc_id, _update in appends]
        for doc_id, update in appends:
            if doc_id == "meta":
                registry.staged_meta.apply(update)
            elif doc_id == "tree":
                registry.staged_tree.apply(update)
        for doc_id in deletes:
            registry.drop(doc_id)
        content = [doc_id for doc_id in doc_ids if doc_id not in ("meta", "tree")]
        if content:
            self._recheck(space, registry, content)
        if batching is not None:
            batching.note_local(appends)
        if "meta" in doc_ids:
            self._refresh_members(space)
            self._notify_meta_watchers(space)

    def _defer_publication(
        self, space: _Space, registry: DocRegistry, appends: tuple[tuple[str, bytes], ...]
    ) -> None:
        with self._lock:
            sync = self._syncs.get(space.info.space_id)
        if sync is None and self.mesh is None:
            return
        rank = {"meta": 0, "tree": 1}
        ordered = sorted(appends, key=lambda item: rank.get(item[0], 2))
        items = tuple(
            (doc_id, update, registry.vectors.get(doc_id, b"\x00")) for doc_id, update in ordered
        )
        self._defer_effect(_Publish(space.info.space_id, items))

    def _maybe_compact(self, registry: DocRegistry, doc_ids: list[str]) -> None:
        for doc_id in doc_ids:
            try:
                if registry.store.needs_compaction(doc_id):
                    state = registry.export_and_swap(doc_id)
                    registry.store.compact(doc_id, state)
            except Exception as exc:
                self._log(
                    "warn",
                    "orgfs.state.compact-failed",
                    spaceId=registry.space_id,
                    docId=doc_id,
                    error=str(exc),
                )

    def _log(self, level: str, event: str, **fields: object) -> None:
        try:
            self._logger(level, event, **fields)
        except Exception:
            pass

    def _needs_post_commit_effects(self) -> bool:
        with self._lock:
            attached = bool(self._syncs)
        return attached or self.mesh is not None or super()._needs_post_commit_effects()

    def _submit_post_commit_effects(
        self, operation_id: str, generation: int, effects: tuple[object, ...]
    ) -> bool:
        publications = [effect for effect in effects if isinstance(effect, _Publish)]
        remaining = tuple(effect for effect in effects if not isinstance(effect, _Publish))
        spaces: list[str] = []
        with self._lock:
            for publication in publications:
                queue = self._publish_queues.setdefault(
                    publication.space_id, deque()
                )
                for item in publication.items:
                    queue.append(item)
                    while len(queue) > PUBLISH_QUEUE_LIMIT:
                        queue.popleft()
                        self._publish_dropped[publication.space_id] = (
                            self._publish_dropped.get(publication.space_id, 0) + 1
                        )
                if publication.space_id not in spaces:
                    spaces.append(publication.space_id)
        for space_id in spaces:
            self.request_broadcast_drain(space_id)
        return super()._submit_post_commit_effects(operation_id, generation, remaining)

    def _space_has_unbroadcast(self, space_id: str) -> bool:
        with self._lock:
            return bool(self._publish_queues.get(space_id))

    def _execute_network_effect(self, space_id: str) -> _FacadeEffectResult:
        failures: list[str] = []
        with self._lock:
            detached = space_id in self._detached_spaces
            queue = self._publish_queues.get(space_id)
            items = tuple(queue) if queue else ()
            if queue:
                queue.clear()
            sync = self._syncs.get(space_id)
        if self._network_effect_stop.is_set() or detached:
            return _FacadeEffectResult(())
        if sync is None and self.mesh is not None and hasattr(self.mesh, "_mesh"):
            try:
                sync = self.mesh._mesh(space_id)
            except Exception as exc:
                failures.append(type(exc).__name__)
        if sync is None:
            return _FacadeEffectResult(tuple(failures))
        for doc_id, update, vector in items:
            try:
                sync.publish(doc_id, update, vector)
            except Exception as exc:
                failures.append(type(exc).__name__)
        return _FacadeEffectResult(tuple(failures))

    def publish_dropped(self, space_id: str) -> int:
        """Publications dropped from the bounded queue of ``space_id``."""

        with self._lock:
            return self._publish_dropped.get(space_id, 0)

    def detach_space(self, space_id: str, timeout: float = 5.0) -> bool:
        if not super().detach_space(space_id, timeout):
            return False
        with self._lock:
            registry = self._registries.pop(space_id, None)
            self._syncs.pop(space_id, None)
            self._publish_queues.pop(space_id, None)
        if registry is not None:
            registry.store.close()
        return True

    def close_effects(self, timeout: float = 5.0) -> bool:
        closed = super().close_effects(timeout)
        if closed:
            with self._lock:
                registries = tuple(self._registries.values())
            for registry in registries:
                try:
                    registry.store.close()
                except Exception:
                    pass
        return closed


__all__ = ["BatchStore", "StateCommit", "_Publish", "row_value"]
