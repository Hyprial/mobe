# Decisions (slice #1667, design group-share-incremental §2.1):
# - ``ChangeLedger`` belongs to one ``DocRegistry`` and is written and taken
#   only under the space lock.  It is not ``DocRegistry.touched``: a vector
#   read feeds that one, and it knows a tree change only as "tree".
# - "All" (``add_all``) asks a listener to list again and compare cursors.
#   ``renew`` also starts a new generation, which ends every cursor of the
#   space: the documents were read from the store again, or cannot be.
# - A directory that moved, vanished or came back reports "all": its children
#   have no change of their own, and one listing is cheaper to get right than
#   a subtree walk.  A new directory reports only itself: a child that was
#   there before it would be an update without its dependency, which admission
#   holds back.
# - Recording runs after the store accepted the commit, so it never raises: a
#   failure to record becomes a new generation.
# - ``owed`` holds the watches whose sink raised.  It lives in the ledger, so a
#   space that is abandoned leaves nothing behind in the watch.
# - Delivery runs on the space worker inside the space lock, after the text
#   snapshots are published.  A sink only counts and sets an event.
"""Which documents a space's commits changed, and who wants to know."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable, Mapping

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document import blocks as block_map
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _facade_locked, _Node, _Space
from mobe.core.runtime.ports import BlockRead, DocumentChanges, DocumentSink, DocumentWatch

if TYPE_CHECKING:
    from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import DocRegistry


class ChangeLedger:
    """The committed changes of one space that no watch has heard of yet."""

    def __init__(self) -> None:
        self.identity = object()
        self.generation = 0
        self.broken = False
        self.owed: set[_Watch] = set()
        self._clear()

    def _clear(self) -> None:
        self.everything = False
        self.paths: set[str] = set()
        self.documents: set[str] = set()

    def add_all(self) -> None:
        self.everything = True

    def renew(self) -> None:
        self.generation += 1
        self.everything = True

    def take(self) -> tuple[bool, set[str], set[str]]:
        taken = self.everything, self.paths, self.documents
        self._clear()
        return taken


@dataclass(frozen=True, slots=True)
class _Cursor:
    registry: object
    generation: int


class _Watch(DocumentWatch):
    def __init__(self, feed: "DocumentFeed", prefix: str, sink: DocumentSink) -> None:
        self._feed = feed
        self.prefix = prefix
        self.sink = sink

    def close(self) -> None:
        self._feed.remove(self)


class DocumentFeed:
    """The document watches of one facade; read without a lock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.watches: tuple[_Watch, ...] = ()

    def add(self, prefix: str, sink: DocumentSink) -> _Watch:
        watch = _Watch(self, prefix, sink)
        with self._lock:
            self.watches = (*self.watches, watch)
        return watch

    def remove(self, watch: _Watch) -> None:
        with self._lock:
            self.watches = tuple(item for item in self.watches if item is not watch)


class FacadeChanges(DocumentChanges):
    """Records the changes of a space and answers ``DocumentChanges``."""

    def watch_documents(self, prefix: str, sink: DocumentSink) -> DocumentWatch:
        return self._document_feed.add(prefix, sink)

    @_facade_locked
    def read_blocks_since(self, space_id: str, path: str, cursor: object | None = None) -> BlockRead:
        space = self._space(space_id)
        node = self._one(space, path)
        if node.kind != "doc" or self._content_doc(space, node.doc_id, None) is None:
            raise OrgFsError("invalid-argument", {"message": "not a text document"})
        if self._content_covered(space, node) is False:
            return BlockRead(cursor=cursor, full=False, blocks={}, removed=frozenset(), pending=True)
        ledger = self._registry(space_id).changes
        return BlockRead(
            cursor=_Cursor(ledger.identity, ledger.generation), full=True,
            blocks=block_map.decode(self._content_doc(space, node.doc_id).value()),
            removed=frozenset(), pending=False,
        )

    def _record_commit(self, registry: DocRegistry, doc_ids: Iterable[str]) -> None:
        """Content documents a saved commit changed; ``tree`` alone says nothing."""

        for doc_id in doc_ids:
            if doc_id == "meta":
                registry.changes.add_all()
            elif doc_id != "tree":
                registry.changes.documents.add(doc_id)

    def _record_nodes(
        self, space: _Space, affected: Iterable[str], changed: str, old_paths: Mapping[str, str | None] | None
    ) -> None:
        """The old and the new path of every node a command changed."""

        ledger = self._ledger(space)
        if ledger is None:
            return
        try:
            for node_id in affected:
                node = space.nodes[node_id]
                if node.kind == "dir" and changed != "created":
                    ledger.add_all()
                    continue
                self._add_paths(ledger, (old_paths or {}).get(node_id), self._path(space, node_id))
        except Exception as error:
            self._record_failed(space, ledger, error)

    def _record_remote_tree(
        self, space: _Space, was: Any, changed: Iterable[str], vanished: Iterable[str]
    ) -> None:
        """Nodes a remote tree update changed, those waiting for content included."""

        ledger = self._ledger(space)
        if ledger is None:
            return
        try:
            rows = set(changed)
            for node_id in {*rows, *vanished, *space.birth_pending}:
                node, before = space.nodes.get(node_id), was.fields.get(node_id)
                same = node is not None and before == (
                    node.parent, node.name, node.kind, node.blob_hash, node.deleted
                )
                if same and node_id not in rows:
                    continue
                if before is not None and not same and "dir" in (before[2], node and node.kind):
                    ledger.add_all()
                    return
                self._add_paths(ledger, was.paths.get(node_id), node and self._path(space, node_id))
        except Exception as error:
            self._record_failed(space, ledger, error)

    @staticmethod
    def _add_paths(ledger: ChangeLedger, *paths: str | None) -> None:
        ledger.paths.update(path for path in paths if path)

    def _ledger(self, space: _Space) -> ChangeLedger | None:
        with self._lock:
            registry = self._registries.get(space.info.space_id)
        return None if registry is None else registry.changes

    def _record_failed(self, space: _Space, ledger: ChangeLedger, error: Exception) -> None:
        ledger.renew()
        self._log("warn", "orgfs.changes.record-failed", spaceId=space.info.space_id, error=str(error))

    def _deliver_changes(self, space_id: str) -> None:
        """Tell every watch what changed since the last delivery; never raises."""

        with self._lock:
            registry, space = self._registries.get(space_id), self._spaces.get(space_id)
        if registry is None:
            return
        ledger = registry.changes
        if registry.broken and not ledger.broken:
            ledger.renew()
        ledger.broken = registry.broken
        everything, found, documents = ledger.take()
        if not (everything or found or documents or ledger.owed):
            return
        paths: frozenset[str] | None = None
        if not everything and space is not None:
            try:
                index = self._bound_index(space, registry)
                nodes: list[_Node] = [node for doc_id in documents for node in index.doc_nodes(doc_id)]
                paths = frozenset((*found, *(self._path(space, node.node_id) for node in nodes)))
            except Exception as error:
                self._record_failed(space, ledger, error)
                ledger.take()
        watches = self._document_feed.watches
        ledger.owed.intersection_update(watches)
        for watch in watches:
            self._tell(space_id, ledger, watch, paths)

    def _tell(self, space_id: str, ledger: ChangeLedger, watch: _Watch, paths: frozenset[str] | None) -> None:
        seen = None
        if paths is not None and watch not in ledger.owed:
            seen = frozenset(path for path in paths if path.startswith(watch.prefix))
            if not seen:
                return
        for notice in (seen, None) if seen is not None else (None,):
            try:
                watch.sink(space_id, notice)
            except Exception as error:
                ledger.owed.add(watch)
                self._log("warn", "orgfs.changes.sink-failed", spaceId=space_id, error=str(error))
            else:
                ledger.owed.discard(watch)
                return


__all__ = ["ChangeLedger", "DocumentFeed", "FacadeChanges"]
