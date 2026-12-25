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
# - Design §9 R14: no rollback snapshot.  A failed commit rebuilds the space
#   from the store (#1550 below).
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
# - A failure while a batch is prepared (a command that fails after it touched a
#   Doc, a merge) sets ``DocRegistry.suspect``: the runner puts the real store
#   back, rebuilds the space and runs the drained commands one at a time.  An
#   append to a document the same batch already deleted would reorder the
#   merged batch, so it fails the same way.
# - Per batch, not per command (lead, 2026-12-21: keep in-batch work
#   minimal): ``_after_local_commit`` under a ``BatchStore`` keeps only the
#   in-memory steps later commands of the batch read (staged meta/tree,
#   coverage marks, dropped documents, member refresh); the vector table, the
#   publication and compaction happen once in ``_flush_batch`` after the merged
#   batch is durable.  A batch holds local writes only, so what is published is
#   the merged batch.
# - ``_stored_text`` (G3, §B.5 item 6) rebuilds a written document from the
#   store alone after the durable commit and compares it with the live one.
# Decision record (#1550, design gui-polls-and-write-locks §B.5.1):
# - The store says how far a failed commit got (``state/interface.py``); no
#   content is compared.  ``_commit_batch`` is the only caller of
#   ``StateStore.commit``, for local batches and remote updates alike: nothing
#   written is an ordinary failure, fully applied or redone at the reopen is a
#   success, anything else is ``SUBMIT_OUTCOME_UNKNOWN``.
# - ``_reopen`` compacts the batch's documents unless it redid the batch: a
#   delta left by a failed or skipped rollback may never have been fsynced, and
#   a repeated request with the same content would then be answered "saved".
# - ``_rebuild`` is the only recovery of memory.  ``DocRegistry.suspect`` asks
#   for it; it runs when the command's own cleanup is done (``_settle_command``),
#   or at once where the command goes on because its write is saved.  When it
#   fails the space is marked broken until the daemon restarts.
# - History rows are staged (``_StagedChange``).  A saved command writes them;
#   after an unknown outcome ``_compare_history`` writes a row for each node the
#   batch meant to change whose version the rebuild did change.
# - A command commits once.  Should one commit again, a failure of the later
#   commit is always unknown, because part of the command is saved.
# - ``_commit_error``: an ``Exception`` with its own code keeps it, a
#   ``ValueError``/``TypeError`` is ``invalid-argument``, and every other one
#   (``OSError``, an interrupt, a native panic) is ``unavailable``.
# Decision record (#2202, design org-agent-list-from-cells §2.3.1):
# - A document whose nodes are all deleted is compacted as soon as its delta
#   holds a record, so overwritten text leaves the disk.  The body is not looked
#   at: compaction keeps it, and the trash only ever holds the last state.
# - ``DocRegistry.deleted_docs`` collects candidates from written rows, remote
#   tree changes and the opening of a space.  Each is checked again when its
#   turn comes, so a restored document or a failed command costs nothing.
# - The space lock is held meanwhile, so a commit or opening stops after
#   ``DELETED_COMPACTIONS`` tries or ``DELETED_COMPACTION_SECONDS``, failed ones
#   and the search for records included, but looks at one document at least.
#   What is left has records and is found again at the next opening, which looks
#   in random order so that no document is always behind the same others.
# - A document that failed is not tried twice by one commit.
"""Local commit path of the state host (design §2.5, §3.3)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import time
from typing import Any, Callable, Iterable, Mapping

from mobe.core.edge.adapters.storage.replicated_spaces.api import NodeInfo, OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import (
    _ContentDocument,
    _FacadeEffectResult,
    _Node,
    _Space,
    _StagedChange,
    _encode_content_frontier,
    unknown_outcome,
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
from mobe.core.edge.adapters.storage.replicated_spaces.state import Batch, CommitNotWritten
from mobe.error.codes import SUBMIT_OUTCOME_UNKNOWN
from mobe.kernel import ipc_errors
from pycrdt import merge_updates


DELETED_COMPACTIONS = 100
DELETED_COMPACTION_SECONDS = 0.25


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
        self.recovered_digest = store.recovered_digest
        self.interrupted = store.interrupted
        self.commits = 0
        self._updates: dict[str, list[bytes]] = {}

    def load(self, doc_id: str) -> bytes | None:
        base = self.store.load(doc_id)
        parts = ([base] if base else []) + self._updates.get(doc_id, [])
        return merge_updates(*parts) if parts else None

    def commit(self, batch: Batch) -> None:
        if batch.deletes:
            raise RuntimeError("a batched command deleted a document")
        self.commits += 1
        for doc_id, update in batch.appends:
            self._updates.setdefault(doc_id, []).append(update)

    def needs_compaction(self, doc_id: str) -> bool:
        return False

    def has_records(self, doc_id: str) -> bool:
        return False

    def compact(self, doc_id: str, state: bytes | None = None) -> None:
        raise RuntimeError("compaction waits for the batch to be durable")

    def close(self) -> None:
        raise RuntimeError("a batching store is never closed")

    def merged(self) -> Batch:
        return Batch(
            appends=tuple((doc_id, merge_updates(*parts)) for doc_id, parts in self._updates.items())
        )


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


type _History = tuple[Iterable[str], str, Mapping[str, str | None]]

_UNKNOWN = "the write may or may not be saved; read it back before writing again"
_SAVED = "the write was saved, but the space could not be opened again"


class StateCommit:
    """Commit coordinator mixin: the single local write path of ``LocalOrgFs``."""

    def _registry(self, space_id: str) -> DocRegistry:
        with self._lock:
            registry = self._registries.get(space_id)
        if registry is None:
            self._raise_space_refusal(space_id)
            raise OrgFsError("unknown-space", {"spaceId": space_id})
        if registry.broken:
            raise OrgFsError("unavailable", {"spaceId": space_id, "message": "state store is broken"})
        return registry

    @staticmethod
    def _preview_write_refusal(space_id: str) -> OrgFsError:
        return OrgFsError(ipc_errors.ORGFS_CONTENT_PENDING, {"spaceId": space_id, "reason": "kept-join-incomplete"})

    def _commit(
        self,
        space: _Space,
        doc_id: str,
        operation: Callable[[], None],
        *,
        broadcast: bool = True,
        history: _History | None = None,
    ) -> None:
        self._commit_many(space, ((doc_id, operation),), history=history)

    def _commit_many(
        self,
        space: _Space,
        operations: Iterable[tuple[str, Callable[[], None]]],
        *,
        deletes: tuple[str, ...] = (),
        history: _History | None = None,
    ) -> None:
        space_id = space.info.space_id
        if not hasattr(self._effect_context, "pending"):
            with self._post_commit_scope(space_id):
                self._effect_context.committed = False
                try:
                    return self._commit_many(space, operations, deletes=deletes, history=history)
                finally:
                    self._settle_command(space_id)
        items = tuple(operations)
        if not items and not deletes:
            return None
        registry = self._registry(space_id)
        if registry.kept_join_meta is not None:
            raise self._preview_write_refusal(space_id)
        batching = isinstance(registry.store, BatchStore)
        partly_saved = self._effect_context.committed
        order = tuple(dict.fromkeys(doc_id for doc_id, _operation in items))
        try:
            documents = {doc_id: registry.document(doc_id) for doc_id in order}
            befores = {doc_id: documents[doc_id].get_state() for doc_id in order}
            for doc_id, operation in items:
                self._run_stamped(registry, doc_id, documents[doc_id], operation)
            batch = Batch(
                appends=tuple((doc_id, documents[doc_id].get_update(befores[doc_id])) for doc_id in order),
                deletes=tuple(deletes),
            )
            if batching:
                registry.store.commit(batch)
        except BaseException as exc:
            registry.stamps.clear()
            registry.suspect = True
            if partly_saved:
                raise unknown_outcome("unknown", _UNKNOWN, spaceId=space_id) from exc
            raise self._commit_error(exc) from exc
        if batching:
            self._after_local_commit(space, registry, batch.appends, batch.deletes)
            return None
        failure = self._commit_batch(space, registry, batch)
        if failure is not None:
            if failure.code == SUBMIT_OUTCOME_UNKNOWN and not registry.broken:
                self._effect_context.doubt = (batch, self._intended(space, history))
            if partly_saved:
                raise unknown_outcome("unknown", _UNKNOWN, spaceId=space_id) from failure
            raise failure
        try:
            self._after_local_commit(space, registry, batch.appends, batch.deletes)
        except BaseException as exc:
            self._log_after_commit(space, "bookkeeping", exc)
            self._require_rebuild(space, registry)
        self._settle_durable(space, registry, batch)
        return None

    def _commit_batch(self, space: _Space, registry: DocRegistry, batch: Batch) -> OrgFsError | None:
        """Commit ``batch``; None when it is saved and memory shows it, else the error."""

        if registry.kept_join_meta is not None:
            return self._preview_write_refusal(space.info.space_id)
        store = registry.store
        usable = store.interrupted is None
        try:
            store.commit(batch)
            self._effect_context.committed = True
            return None
        except BaseException as exc:
            registry.stamps.clear()
            registry.suspect = True
            error = exc
        if isinstance(error, CommitNotWritten):
            error = error.__cause__ or error
            outcome, failure = "absent", self._commit_error(error)
        else:
            left = store.interrupted if usable else None
            reopened = self._reopen(space, registry, batch, left.digest if left else None)
            saved = left is not None and (
                left.applied or (reopened and registry.store.recovered_digest == left.digest)
            )
            self._effect_context.committed = self._effect_context.committed or saved
            outcome = "saved" if saved else "unknown"
            failure = unknown_outcome(outcome, _SAVED if saved else _UNKNOWN, spaceId=space.info.space_id)
        self._log(
            "warn", "orgfs.state.commit-failed",
            spaceId=space.info.space_id, error=str(error) or type(error).__name__, outcome=outcome,
        )
        if outcome == "saved" and self._rebuild(space, registry):
            return None
        failure.__cause__ = error
        return failure

    def _reopen(
        self, space: _Space, registry: DocRegistry, batch: Batch, digest: str | None
    ) -> bool:
        """Replace a disabled store; False leaves the space broken (design §2.5)."""

        space_id = space.info.space_id
        try:
            registry.store.close()
        except BaseException as exc:
            self._log("warn", "orgfs.state.close-failed", spaceId=space_id, error=str(exc))
        try:
            registry.store = store = self._store_factory(space_id, False)
            if digest is None or store.recovered_digest != digest:
                for doc_id in dict.fromkeys((*(item[0] for item in batch.appends), *batch.deletes)):
                    store.compact(doc_id)
        except BaseException as exc:
            registry.broken = True
            registry.snapshots = {}
            self._log("error", "orgfs.state.reopen-failed", spaceId=space_id, error=str(exc))
            return False
        self._log("warn", "orgfs.state.reopened", spaceId=space_id)
        return True

    def _rebuild(self, space: _Space, registry: DocRegistry) -> bool:
        """Read everything held in memory from the store again; False breaks the space."""

        registry.snapshots = {}
        if registry.broken:
            return False
        try:
            registry.reset(registry.store)
            self._rematerialize(space)
            for node in space.nodes.values():
                if node.kind == "doc" and node.doc_id:
                    registry.mark(node.doc_id, None)
        except BaseException as exc:
            registry.broken = True
            registry.snapshots = {}
            self._log("error", "orgfs.state.rebuild-failed", spaceId=space.info.space_id, error=str(exc))
            return False
        return True

    def _require_rebuild(self, space: _Space, registry: DocRegistry) -> None:
        if not self._rebuild(space, registry):
            raise OrgFsError(
                "unavailable", {"spaceId": space.info.space_id, "message": "state store is broken"}
            )

    def _settle_command(self, space_id: str) -> None:
        """Rebuild after a failed command, once its own cleanup has run."""

        doubt, self._effect_context.doubt = self._effect_context.doubt, None
        with self._lock:
            registry, space = self._registries.get(space_id), self._spaces.get(space_id)
        if registry is None or space is None or isinstance(registry.store, BatchStore):
            return
        if registry.suspect and self._rebuild(space, registry) and doubt is not None:
            self._compare_history(space, registry, *doubt)

    @staticmethod
    def _intended(space: _Space, history: _History | None) -> list[_StagedChange]:
        if history is None:
            return []
        affected, changed, old_paths = history
        return [
            _StagedChange(space, space.nodes[node_id], changed, old_paths.get(node_id), space.nodes[node_id].version)
            for node_id in affected
        ]

    def _compare_history(
        self, space: _Space, registry: DocRegistry, batch: Batch, changes: Iterable[_StagedChange],
    ) -> None:
        """Stage a row for each intended change that the rebuilt space shows."""

        before: dict[str, str] = {}
        try:
            for change in changes:
                node_id = change.node.node_id
                current = space.nodes.get(node_id)
                known = before.setdefault(node_id, change.before)
                if (current.version if current is not None else "") == known:
                    continue
                if current is None:
                    self._reinstate(space, [change.node])
                self._finish(space, [node_id], change.changed, old_paths={node_id: change.old_path})
                if current is None:
                    space.nodes.pop(node_id, None)
                    registry.doc_index = None
            if any(doc_id == "meta" for doc_id, _update in batch.appends):
                self._notify_meta_watchers(space)
        except BaseException as exc:
            self._log_after_commit(space, "history", exc)
            self._rebuild(space, registry)

    def _reinstate(self, space: _Space, nodes: Iterable[_Node]) -> None:
        """Put permanently deleted nodes back for as long as their rows are written."""

        for node in nodes:
            node.deleted = True
            space.nodes[node.node_id] = node
            self._note_node(space, node)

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
        code = getattr(exc, "code", None) if isinstance(exc, Exception) else None
        if not isinstance(code, str):
            code = "invalid-argument" if invalid else "unavailable"
        details = dict(getattr(exc, "details", {}) or {})
        details.setdefault("message", str(exc) or type(exc).__name__)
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
        if node.deleted and node.doc_id:
            registry.deleted_docs[node.doc_id] = None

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

        self._commit(space, "tree", apply, history=(affected, changed, old_paths or {}))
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
        self, space: _Space, registry: DocRegistry, batch: Batch, staged: Iterable[object]
    ) -> OrgFsError | None:
        """Commit a prepared batch once; the error is every writing command's."""

        if batch.appends or batch.deletes:
            failure = self._commit_batch(space, registry, batch)
            if failure is not None:
                if failure.code == SUBMIT_OUTCOME_UNKNOWN:
                    changes = [item for item in staged if isinstance(item, _StagedChange)]
                    self._effect_context.doubt = (batch, changes)
                return failure
            self._settle_durable(space, registry, batch)
        return None

    def _settle_durable(self, space: _Space, registry: DocRegistry, batch: Batch) -> None:
        """Vectors, publication and compaction of a durable commit."""

        doc_ids = [doc_id for doc_id, _update in batch.appends]
        try:
            for doc_id in doc_ids:
                registry.document(doc_id)
            registry.refresh_vectors(doc_ids)
            registry.forget_vectors(list(batch.deletes))
        except BaseException as exc:
            self._log_after_commit(space, "vectors", exc)
            self._require_rebuild(space, registry)
        try:
            self._defer_publication(space, registry, batch.appends)
        except BaseException as exc:
            self._log_after_commit(space, "publication", exc)
        try:
            self._maybe_compact(space, registry, doc_ids)
        except BaseException as exc:
            registry.suspect = True
            self._log_after_commit(space, "compaction", exc)

    def _finish(self, space: _Space, affected: Iterable[str], changed: str, **options: Any) -> None:
        affected = tuple(affected)
        nodes = [space.nodes[node_id] for node_id in affected]
        staged = len(self._effect_context.pending)
        try:
            super()._finish(space, affected, changed, **options)
        except BaseException as exc:
            registry = self._registry(space.info.space_id)
            if isinstance(registry.store, BatchStore):
                raise
            del self._effect_context.pending[staged:]
            self._log_after_commit(space, "events", exc)
            self._require_rebuild(space, registry)
            try:
                self._reinstate(space, [node for node in nodes if node.node_id not in space.nodes])
                super()._finish(space, affected, changed, **options)
            except BaseException as retry_error:
                registry.suspect = True
                self._log_after_commit(space, "events", retry_error)
                raise

    def _log_after_commit(self, space: _Space, step: str, error: BaseException) -> None:
        self._log(
            "error", "orgfs.state.after-commit-failed",
            spaceId=space.info.space_id, step=step, error=str(error) or type(error).__name__,
        )

    def _stored_text(self, space_id: str, info: NodeInfo) -> str | None:
        """The text on disk; None when a later write replaced it or it cannot be read."""

        registry, space = self._registry(space_id), self._space(space_id)
        node = space.nodes.get(info.node_id)
        if node is None or node.version != info.version or not info.doc_id:
            return None
        try:
            stored = _ContentDocument(
                client_id=registry.client_id, update=registry.store.load(info.doc_id)
            ).value()
            live = registry.content(info.doc_id).value()
        except BaseException as exc:
            self._log_after_commit(space, "verification", exc)
            return None
        if stored != live:
            raise OrgFsError("unavailable", {"spaceId": space_id, "message": "the stored text differs"})
        return stored

    def _after_local_commit(
        self,
        space: _Space,
        registry: DocRegistry,
        appends: tuple[tuple[str, bytes], ...],
        deletes: tuple[str, ...],
    ) -> None:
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
            (doc_id, update, registry.vectors.get(doc_id) or registry.document(doc_id).get_state())
            for doc_id, update in ordered
        )
        self._defer_effect(_Publish(space.info.space_id, items))

    def _maybe_compact(self, space: _Space, registry: DocRegistry, doc_ids: list[str]) -> None:
        candidates, registry.deleted_docs = registry.deleted_docs, {}
        for doc_id in doc_ids:
            if self._compact_when(registry, doc_id, registry.store.needs_compaction):
                candidates.pop(doc_id, None)
            elif doc_kind(doc_id) == "content":
                candidates[doc_id] = None
        tried = 0
        deadline = time.monotonic() + DELETED_COMPACTION_SECONDS
        for doc_id in candidates:
            node = self._doc_node(space, doc_id)
            if node is not None and node.deleted:
                tried += self._compact_when(registry, doc_id, registry.store.has_records)
            if tried >= DELETED_COMPACTIONS or time.monotonic() >= deadline:
                break

    def _compact_when(self, registry: DocRegistry, doc_id: str, due: Callable[[str], bool]) -> bool:
        """Compact ``doc_id`` if ``due``; whether it was tried, successfully or not."""

        try:
            if not due(doc_id):
                return False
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
        return True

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

    def detach_space(
        self, space_id: str, timeout: float = 5.0, *, before_drop: Callable[[], None] | None = None,
    ) -> bool:
        if not super().detach_space(space_id, timeout, before_drop=before_drop):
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
