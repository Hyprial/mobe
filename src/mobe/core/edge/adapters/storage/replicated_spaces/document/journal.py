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
# - A sink may raise anything, cancellation included, and the commit it runs
#   after is already saved: each call is caught by itself, the other watches are
#   told, and a second attempt with "all" follows at once.  ``owed`` holds the
#   watches whose second attempt failed too, until the space's next delivery.
#   It lives in the ledger and holds them weakly, so neither an abandoned space
#   nor a closed watch leaves anything behind.
# - Delivery runs on the space worker inside the space lock, after the text
#   snapshots are published.  A sink only counts and sets an event.
# - A space enters the listing when its join is confirmed and leaves it when it
#   is detached, without a commit; both report "all" (``_deliver_all``).
#   ``detach_space`` does so while the registry is still registered.
# Decisions (slice #1667, design group-share-incremental §2.2):
# - ``BlockJournal`` keeps, per block document, the names of its changed keys.
#   It belongs to the registry and not to a ``Doc``: evicting a document or
#   exchanging its instance for an equal one does not touch it.
# - A subscription lives only as long as one change (``recording``).  pycrdt
#   0.14.9 binds ``Subscription`` to the thread that made it: released with
#   its ``Map`` on another thread it leaks and goes on firing, and
#   ``unobserve`` there panics (KP-485).
#   Readers load documents on their own threads and the worker replaces them,
#   so a subscription that lives with the instance cannot be released safely.
# - Two places change a content document: ``_run_stamped`` (every local
#   operation) and ``_accept_remote``.  Both are inside ``recording``;
#   ``block_journal/test_change_sites.py`` fails when a third appears.
# - Getting the ``blocks`` root of a text document creates it, so a document
#   is observed only when it already is a block map.  One that becomes a block
#   map starts a new log, because its log is dropped before the change.  No
#   error of the recording may come out of the write: the callback turns one
#   into a new epoch, and a failed subscribe or release drops the log.  A
#   state vector does not move on a delete, so nothing here compares vectors.
# - Names are recorded before the store commit.  The worker holds the space
#   lock until the batch is durable or recovered, and a recovery clears the
#   journal and starts a new ledger generation; readers take the same lock.
# - A document past ``KEYS_PER_DOCUMENT`` loses its oldest names, which ends
#   only the cursors older than those; past ``KEYS_PER_SPACE`` the documents
#   used longest ago lose their whole log.  ``filled`` holds only the logs with
#   names, so an overflow touches each victim once and no document that has not
#   changed since it was read.
# - Text and atomic JSON documents have no block log: every read is full.
"""Which documents and blocks a space's commits changed, and who wants to know."""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Iterable, Iterator, Mapping
from weakref import WeakSet

from pycrdt import Doc, Map, Subscription

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document import blocks as block_map
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _facade_locked, _Node, _Space
from mobe.core.runtime.ports import BlockRead, DocumentChanges, DocumentSink, DocumentWatch

if TYPE_CHECKING:
    from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import DocRegistry


KEYS_PER_DOCUMENT = 1024
KEYS_PER_SPACE = 16 * 1024


def described(error: BaseException) -> str:
    """The text of ``error``, or its type when it cannot be written out."""

    try:
        return str(error)
    except BaseException:
        return type(error).__name__


class KeyLog:
    """The changed keys of one block document, each with its latest sequence."""

    def __init__(self, journal: "BlockJournal", doc_id: str) -> None:
        self._journal = journal
        self._doc_id = doc_id
        self.keys: OrderedDict[str, int] = OrderedDict()
        self.sequence = 0
        self.forget()

    def forget(self) -> None:
        """Drop every name; cursors taken before are no longer known."""

        self._journal.size -= len(self.keys)
        self._journal.filled.pop(self._doc_id, None)
        self.keys.clear()
        self.epoch = object()
        self.start = self.sequence

    def add(self, keys: Iterable[str]) -> None:
        before = len(self.keys)
        self.sequence += 1
        for key in keys:
            self.keys[key] = self.sequence
            self.keys.move_to_end(key)
        while len(self.keys) > KEYS_PER_DOCUMENT:
            _key, self.start = self.keys.popitem(last=False)
        self._journal.size += len(self.keys) - before
        if self.keys:
            self._journal.filled[self._doc_id] = self
            self._journal.filled.move_to_end(self._doc_id)

    def record(self, event: Any) -> None:
        try:
            self.add(event.keys)
        except Exception:
            self.forget()


class BlockJournal:
    """The key logs of the block documents of one space."""

    def __init__(self) -> None:
        self.size = 0
        self.logs: dict[str, KeyLog] = {}
        self.filled: OrderedDict[str, KeyLog] = OrderedDict()

    @contextmanager
    def recording(self, doc_id: str, doc: Doc) -> Iterator[None]:
        """Record the keys that the body changes in ``doc``, on this thread.

        Goes around the transaction of the change: events come when it ends.
        """

        observed = self._observe(doc_id, doc)
        try:
            yield
        finally:
            self._release(doc_id, observed)

    def _observe(self, doc_id: str, doc: Doc) -> tuple[Map, Subscription] | None:
        """Subscribe, or drop the log when the names of this change are not recorded."""

        try:
            if block_map.ROOT in doc.keys():
                blocks = doc.get(block_map.ROOT, type=Map)
                return blocks, blocks.observe(self.log(doc_id).record)
        except Exception:
            pass
        self.drop(doc_id)
        return None

    def _release(self, doc_id: str, observed: tuple[Map, Subscription] | None) -> None:
        if observed is None:
            return
        blocks, subscription = observed
        try:
            blocks.unobserve(subscription)
        except Exception:
            self.drop(doc_id)
        self._trim()

    def _trim(self) -> None:
        while self.size > KEYS_PER_SPACE and self.filled:
            next(iter(self.filled.values())).forget()

    def log(self, doc_id: str) -> KeyLog:
        """The log of ``doc_id``, now the most recently used one."""

        log = self.logs.get(doc_id)
        if log is None:
            log = self.logs[doc_id] = KeyLog(self, doc_id)
        if doc_id in self.filled:
            self.filled.move_to_end(doc_id)
        return log

    def drop(self, doc_id: str) -> None:
        log = self.logs.pop(doc_id, None)
        if log is not None:
            log.forget()

    def clear(self) -> None:
        self.size = 0
        self.logs.clear()
        self.filled.clear()


class ChangeLedger:
    """The committed changes of one space that no watch has heard of yet."""

    def __init__(self) -> None:
        self.identity = object()
        self.generation = 0
        self.broken = False
        self.owed: WeakSet[_Watch] = WeakSet()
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
    epoch: object
    sequence: int


def _whole(content: str) -> dict[str, str]:
    """The blocks a text document spells out, as readers of whole documents take them."""

    try:
        values = json.loads(content)
    except ValueError as error:
        raise OrgFsError("invalid-argument", {"message": "invalid block document"}) from error
    if not isinstance(values, dict) or not all(isinstance(value, str) for value in values.values()):
        raise OrgFsError("invalid-argument", {"message": "invalid block document"})
    return values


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

    def read_blocks_since(self, space_id: str, path: str, cursor: object | None = None) -> BlockRead:
        return self._locked_blocks_since(space_id, path, cursor)

    @_facade_locked
    def _locked_blocks_since(self, space_id: str, path: str, cursor: object | None) -> BlockRead:
        space = self._space(space_id)
        node = self._one(space, path)
        if node.kind != "doc" or self._content_doc(space, node.doc_id, None) is None:
            raise OrgFsError("invalid-argument", {"message": "not a text document"})
        if self._content_covered(space, node) is False:
            return BlockRead(cursor=cursor, full=False, blocks={}, removed=frozenset(), pending=True)
        registry, document = self._registry(space_id), self._content_doc(space, node.doc_id)
        if not document.is_block_map or document.is_atomic_json:
            return BlockRead(
                cursor=None, full=True, blocks=_whole(document.value()), removed=frozenset(), pending=False
            )
        blocks = document.doc.get(block_map.ROOT, type=Map)
        log, ledger = registry.journal.log(node.doc_id), registry.changes
        now = _Cursor(ledger.identity, ledger.generation, log.epoch, log.sequence)
        known = (
            isinstance(cursor, _Cursor)
            and replace(cursor, sequence=log.sequence) == now
            and log.start <= cursor.sequence <= log.sequence
        )
        if not known:
            return BlockRead(cursor=now, full=True, blocks=blocks.to_py(), removed=frozenset(), pending=False)
        keys: list[str] = []
        for key in reversed(log.keys):
            if log.keys[key] <= cursor.sequence:
                break
            keys.append(key)
        return BlockRead(
            cursor=now, full=False, blocks={key: blocks[key] for key in keys if key in blocks},
            removed=frozenset(key for key in keys if key not in blocks), pending=False,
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
        self._log("warn", "orgfs.changes.record-failed", spaceId=space.info.space_id, error=described(error))

    def _deliver_all(self, space_id: str) -> None:
        """Report a space that has just entered the listing or left it."""

        with self._lock:
            registry = self._registries.get(space_id)
        if registry is not None:
            registry.changes.add_all()
            self._deliver_changes(space_id)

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
        if not (everything or found or documents or len(ledger.owed)):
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
        for notice in (seen, None):
            try:
                watch.sink(space_id, notice)
            except BaseException as error:
                ledger.owed.add(watch)
                self._log("warn", "orgfs.changes.sink-failed", spaceId=space_id, error=described(error))
            else:
                ledger.owed.discard(watch)
                return


__all__ = ["BlockJournal", "ChangeLedger", "DocumentFeed", "FacadeChanges", "described"]
