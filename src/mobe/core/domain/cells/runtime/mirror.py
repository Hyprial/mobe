"""The OrgFS side of the cell runtime: read, scan and write cell documents.

Decision notes (phase A, S3):

- Only the public ``OrgFs`` protocol is used (``mkdir``, ``listdir``,
  ``read_text_snapshot``, ``document_authors``, ``write_text``).  Every call
  runs on the runtime thread; nothing here is reachable from a lookup.
- A read is trusted only after ``codec.verify`` against the document's OrgFS
  authors, the space owner and the caller's ``writer_of`` (the writer
  bindings of the pass, passed on every call; the mirror holds none).  A
  rejected (space, node, version) is logged once: ``warn``, except
  ``authority-unbound`` (another identity's document, the normal case for
  every foreign cell) at ``info``.
- Writes always carry an expectation: ``expect_version`` of the last copy the
  runtime saw, or ``create_only`` when it knows of none, so a concurrent
  writer surfaces as ``stale-write`` instead of being overwritten.
- An untrusted document comes back as a ``Rejection`` (not as absent) so the
  runtime can tell it from a missing one and block that copy instead of
  writing over it.  Rejections are remembered per (space, node, version) in
  a bounded insertion-ordered map, oldest dropped first;
  ``forget_rejections`` clears it when the writer bindings change.
- Nothing here removes a document, or rewrites one readers will not adopt
  (contract OC0 D1, §1.10).  Documents at a writer's own path are put right by
  ``CellDocumentsPort`` (#1747, #1689), not here.
- Documents are found and written by node id (``places``), so two nodes with one
  path never stop a read or a write.  When several documents of one cell pass
  ``verify``, every device takes the same one (``copy_rank``).
- An agent scan reads the local writer's own directory and the old layout; the
  latter comes back with ``old_layout`` set.  Other owners' directories are not
  read here.
- A batch shares the Agent directory listing within one flush or one missing
  check. Each cell is visited once per space in that phase. The missing check
  starts fresh after flush. Stale writes always reread live storage; create_only
  and expect_version remain the final guards against races.
- A write takes two checks from its caller and runs both once it knows the
  version it writes over or that the path is empty: ``before_directory`` ahead
  of creating the writer's directory, ``before_write`` ahead of the document.
- A pending retirement lists both Agent layouts together so a move cannot
  fall between them. Each snapshot must match its listed location and version.
  List again after the reads. A rejected document can be replaced, and an
  empty directory can mean a move to a newly arrived duplicate. If the Agent
  directory itself is duplicated, list from their common root in one call.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any

from mobe.core.domain.cells.codec import decode, encode, verify
from mobe.core.domain.cells.model import Cell, CellError
from mobe.core.domain.cells.ports import CellIdentity, SpaceRef
from mobe.core.domain.cells.runtime.layout import cell_filename, cell_id_from_filename, cell_path
from mobe.core.domain.cells.runtime.places import (
    ROOT,
    cell_documents,
    kind_directories,
    make_writer_directory,
    writer_directories,
)
from mobe.core.domain.cells.kinds.user.interface import is_user_home, user_identity_error
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFs, OrgFsError
from mobe.core.runtime.ports import StorageError

_ABSENT_CODES = frozenset({"unknown-doc", "unknown-space", "content_pending", "ORGFS_CONTENT_PENDING"})
_VANISHED = frozenset({"unknown-doc", "not-found"})
MAX_REJECTIONS = 4096
WriterOf = Callable[[str], str | None]
AgentListing = tuple[dict[str, list[Any]], dict[str, list[Any]]]


@dataclass(frozen=True, slots=True)
class RemoteCopy:
    """One verified cell document as read from one space."""

    cell: Cell
    space_id: str
    node_id: str
    version: str
    old_layout: bool = False


@dataclass(frozen=True, slots=True)
class Rejection:
    """A document at a cell's path that readers must not trust."""

    cell_id: str
    space_id: str
    node_id: str
    version: str
    reason: str
    old_layout: bool = False


@dataclass(frozen=True, slots=True)
class WithdrawalBlank:
    cell_id: str
    node_id: str
    version: str
    path: str


ReadResult = RemoteCopy | Rejection


class DocumentDeferred(Exception):
    """One cell could not get a stable read of its listed documents."""


def copy_rank(cell: Cell, node_id: str) -> tuple[int, int, str, str]:
    """The order in which every device picks one of several documents of a cell."""

    return cell.revision, cell.updated_at_ms, encode(cell), node_id


class CellMirror:
    """OrgFS reader/writer for cell documents on the pass thread."""

    def __init__(
        self, fs: OrgFs, *, identity: CellIdentity | None = None, logger: Callable[..., None] | None = None,
    ) -> None:
        self._fs = fs
        self._identity = identity
        self._logger = logger
        self._rejected: OrderedDict[tuple[str, str, str], str] = OrderedDict()

        self._agent_rows: dict[str, dict[str, list[Any]]] | None = None
        self._create_dirs: dict[str, str] = {}
        self._legacy: dict[str, dict[str, list[Any]]] = {}

    @contextmanager
    def agent_batch(self, *, enabled: bool) -> Iterator[None]:
        """Share listings only for the duration of this pass phase."""
        self._agent_rows = {} if enabled else None
        try:
            yield
        finally:
            self._agent_rows = None
            self._create_dirs.clear()
            self._legacy.clear()

    def legacy_blank(self, space: SpaceRef, cid: str) -> bool:
        """Defer a create until scan can journal a blank in the old layout."""
        sid = space.space_id
        rows = self._legacy.get(sid)
        if rows is None:
            directories = kind_directories(self._fs, sid, "agent", space.owner)
            rows = cell_documents(self._fs, sid, directories)
            if self._agent_rows is not None:
                self._legacy[sid] = rows
        for row in rows.get(cid, ()):
            if row.kind != "doc":
                continue
            node = f"id:{row.node_id}"
            try:
                snapshot = self._fs.read_text_snapshot(sid, node)
                if (snapshot.content.strip() == "{}" and snapshot.node.path == cell_path("agent", cid)
                        and set(self._fs.document_authors(sid, node)) == {self._writer(space)}):
                    return True
            except StorageError as error:
                if error.code not in _VANISHED:
                    raise
        return False

    def read(
        self, space: SpaceRef, kind: str, cell_id: str, writer_of: WriterOf
    ) -> ReadResult | None:
        """The copy of one cell at its path: verified, rejected, or None when absent."""

        rows = cell_documents(self._fs, space.space_id, self._directories(space, kind))
        try:
            return self._best(space, kind, rows.get(cell_id, []), cell_id, writer_of)
        except Exception as error:
            if kind != "agent":
                raise
            raise DocumentDeferred(type(error).__name__) from error

    def agent_listing(self, space: SpaceRef) -> AgentListing:
        """List both layouts together, for cleanup records only. Rows are chosen by path and
        come in listing order; the scan ranks duplicate directories and lists for itself.
        """
        sid = space.space_id
        directories = kind_directories(self._fs, sid, "agent", space.owner)
        if not directories:
            return {}, {}
        parent = directories[0] if len(directories) == 1 else ROOT
        current, old = {}, {}
        writer = self._writer(space)
        for row in self._fs.listdir(sid, parent, recursive=True):
            if row.deleted or row.kind != "doc":
                continue
            cid = cell_id_from_filename(row.name)
            if cid is None:
                continue
            if row.path == cell_path("agent", cid, writer):
                current.setdefault(cid, []).append(row)
            elif row.path == cell_path("agent", cid):
                old.setdefault(cid, []).append(row)
        return current, old

    def scan(
        self,
        space: SpaceRef,
        kind: str,
        writer_of: WriterOf,
        unchanged: Callable[[str, str, str], bool] = lambda _cell_id, _node_id, _version: False,
        *, failed: dict[str, str] | None = None, blanks: list[WithdrawalBlank] | None = None,
    ) -> tuple[ReadResult, ...]:
        """Every *kind* document in *space* whose (cell, node, version) is not *unchanged*."""

        if kind == "user" and not is_user_home(space, self._identity):
            return ()
        try:
            current = cell_documents(self._fs, space.space_id, self._directories(space, kind))
            old = cell_documents(
                self._fs, space.space_id,
                kind_directories(self._fs, space.space_id, kind, space.owner) if kind == "agent" else [],
            )
        except OrgFsError as error:
            if error.code in _ABSENT_CODES:
                return ()
            raise
        copies: list[ReadResult] = []
        for cell_id, rows in current.items():
            try:
                if len(rows) == 1 and unchanged(
                    cell_id, str(rows[0].node_id), str(rows[0].version)
                ):
                    continue
                copy = self._best(space, kind, rows, cell_id, writer_of, blanks)
            except Exception as error:
                if failed is None:
                    raise
                failed[cell_id] = type(error).__name__
                continue
            if copy is not None:
                copies.append(copy)
        for cell_id, rows in old.items():
            for row in rows:
                if row.kind != "doc" or unchanged("", str(row.node_id), str(row.version)):
                    continue
                try:
                    copy = self._read_node(
                        space, kind, str(row.node_id), cell_id, writer_of, blanks, old=True
                    )
                except Exception as error:
                    if isinstance(error, StorageError) and error.code in _VANISHED:
                        continue
                    if failed is None:
                        raise
                    failed[cell_id] = type(error).__name__
                    continue
                if copy is not None:
                    copies.append(replace(copy, old_layout=True))
        return tuple(copies)

    def write(
        self, space: SpaceRef, cell: Cell, expect: tuple[str, str] | None,
        *, before_write: Callable[[], None] | None = None,
        before_directory: Callable[[], None] | None = None,
    ) -> tuple[str, str]:
        """Write *cell* to *space* over the *expect* (node, version); returns the new pair."""

        if cell.kind == "user":
            reason = user_identity_error(cell.authority, cell.params, self._identity)
            if reason or not is_user_home(space, self._identity):
                raise CellError(reason or "space-mismatch", "user cell requires its owner home")
        content = encode(cell)
        if expect is not None:
            if before_write is not None:
                before_write()
            node = self._fs.write_text(
                space.space_id, f"id:{expect[0]}", content, expect_version=expect[1]
            )
            return node.node_id, str(node.version)
        if self.stat(space, cell.kind, cell.cell_id) is not None:
            raise OrgFsError("stale-write", {"message": f"{cell.cell_id} already has a document"})
        batch = cell.kind == "agent" and self._agent_rows is not None
        directory = self._create_dirs.get(space.space_id) if batch else None
        if directory is None:
            if before_directory is not None:
                before_directory()
            directory = make_writer_directory(
                self._fs, space.space_id, cell.kind, space.owner, self._writer(space)
            )
            if batch:
                self._create_dirs[space.space_id] = directory
        if before_write is not None:
            before_write()
        node = self._fs.write_text(
            space.space_id, f"{directory}/{cell_filename(cell.cell_id)}", content, create_only=True
        )
        return node.node_id, str(node.version)

    def documents(
        self, space: SpaceRef, cell_id: str, writer_of: WriterOf
    ) -> tuple[bool, tuple[ReadResult, ...]]:
        """Return current-layout presence and both layouts' reads for a retirement."""

        results = self.agent_documents(space, {cell_id}, writer_of)
        result = results.get(cell_id)
        if isinstance(result, DocumentDeferred):
            raise result
        if result is None:
            return False, ()
        return result[0], result[1]

    def agent_documents(
        self, space: SpaceRef, cell_ids: set[str], writer_of: WriterOf, *, listing: AgentListing | None = None,
    ) -> dict[str, tuple[bool, tuple[ReadResult, ...], list[WithdrawalBlank]] | DocumentDeferred]:
        """Share both listings across cleanup records. A changed version defers only its Agent."""

        def locations(layouts: AgentListing) -> dict[str, dict[str, tuple[str, str]]]:
            rows = {}
            for layout in layouts:
                for cid in cell_ids.intersection(layout):
                    for row in layout[cid]:
                        rows.setdefault(cid, {})[row.node_id] = (row.path, row.version)
            return rows

        listed = locations(listing or self.agent_listing(space))
        results = {}
        for cid, rows in listed.items():
            found: list[ReadResult] = []
            blanks: list[WithdrawalBlank] = []
            current = False
            try:
                for node_id, location in rows.items():
                    old = location[0] == cell_path("agent", cid)
                    current |= not old
                    copy = self._read_node(
                        space, "agent", node_id, cid, writer_of, blanks,
                        old=old, strict=True, listed=location,
                    )
                    if copy is not None:
                        found.append(replace(copy, old_layout=old))
                results[cid] = current, tuple(found), blanks
            except Exception as error:
                results[cid] = DocumentDeferred(type(error).__name__)
        after = locations(self.agent_listing(space))
        for cid in listed.keys() | after.keys():
            if listed.get(cid) != after.get(cid):
                results[cid] = DocumentDeferred("listing-changed")
        return results

    def stat(self, space: SpaceRef, kind: str, cell_id: str) -> tuple[str, str] | None:
        """Check current-layout metadata by node id without reading document bodies."""
        batch = self._agent_rows if kind == "agent" else None
        rows = batch.get(space.space_id) if batch is not None else None
        if rows is None:
            rows = cell_documents(self._fs, space.space_id, self._directories(space, kind))
            if batch is not None:
                batch[space.space_id] = rows
        if cell_id not in rows:
            return None
        row = rows[cell_id][0]
        return str(row.node_id), str(row.version)

    def forget_rejections(self) -> None:
        """Drop every remembered rejection (the writer bindings changed)."""

        self._rejected.clear()

    def _writer(self, space: SpaceRef) -> str:
        return self._identity.writer if self._identity is not None else space.owner

    def _directories(self, space: SpaceRef, kind: str) -> list[str]:
        return writer_directories(self._fs, space.space_id, kind, space.owner, self._writer(space))

    def _best(
        self, space: SpaceRef, kind: str, rows: list[Any], cell_id: str, writer_of: WriterOf,
        blanks: list[WithdrawalBlank] | None = None,
    ) -> ReadResult | None:
        found = [
            self._read_node(space, kind, str(row.node_id), cell_id, writer_of, blanks)
            for row in rows if row.kind == "doc"
        ]
        copies = [copy for copy in found if isinstance(copy, RemoteCopy)]
        if copies:
            return max(copies, key=lambda copy: copy_rank(copy.cell, copy.node_id))
        return next((copy for copy in found if copy is not None), None)

    def _read_node(
        self,
        space: SpaceRef,
        kind: str,
        node_id: str,
        cell_id: str,
        writer_of: WriterOf,
        blanks: list[WithdrawalBlank] | None = None,
        *,
        old: bool = False,
        strict: bool = False,
        listed: tuple[str, str] | None = None,
    ) -> ReadResult | None:
        path = f"id:{node_id}"
        try:
            snapshot = self._fs.read_text_snapshot(space.space_id, path)
        except StorageError as error:
            if not strict and not old and error.code in _ABSENT_CODES:
                return None
            raise
        if listed is not None and (
            snapshot.node.node_id != node_id
            or (snapshot.node.path, snapshot.version) != listed
        ):
            raise StorageError("publication-deferred")
        if kind == "agent":
            writer = self._writer(space)
            expected = cell_path(kind, cell_id, None if old else writer)
            if snapshot.node.path != expected:
                return None
            if snapshot.content.strip() == "{}":
                authors = set(self._fs.document_authors(space.space_id, path))
                if authors == {writer}:
                    if blanks is not None:
                        blanks.append(WithdrawalBlank(cell_id, node_id, str(snapshot.version), expected))
                    return None
                if old and len(authors) == 1:
                    return None
        version = str(snapshot.version)
        key = (space.space_id, snapshot.node.node_id, version)
        known = self._rejected.get(key)
        if known is not None:
            return Rejection(cell_id, *key, known)
        try:
            cell = decode(snapshot.content)
            authors = tuple(self._fs.document_authors(space.space_id, path))
        except CellError as error:
            return self._reject(cell_id, key, error.code)
        reason = verify(
            cell,
            authors=authors,
            space_owner=space.owner,
            writer_of=writer_of,
            kind=kind,
            cell_id=cell_id,
            space_role=space.role,
            space_org=space.org,
            identity=self._identity,
        )
        if reason is not None:
            return self._reject(cell_id, key, reason)
        return RemoteCopy(cell, space.space_id, snapshot.node.node_id, version)

    def _reject(self, cell_id: str, key: tuple[str, str, str], reason: str) -> Rejection:
        self._rejected[key] = reason
        while len(self._rejected) > MAX_REJECTIONS:
            self._rejected.popitem(last=False)
        rejection = Rejection(cell_id, *key, reason)
        if self._logger is None:
            return rejection
        try:
            self._logger(
                "info" if reason == "authority-unbound" else "warn",
                "cells", "cell.document_rejected",
                space=key[0], node=key[1], version=key[2], reason=reason,
            )
        except Exception:  # noqa: BLE001 - logging never breaks a read
            pass
        return rejection


__all__ = ["CellMirror", "MAX_REJECTIONS", "ReadResult", "Rejection", "RemoteCopy", "WriterOf", "copy_rank"]
