# Decision notes (#1747, #1689):
# - The org cell document belongs to the space owner and an agent cell document to
#   the owner its path names.  Other members' local writes are refused by the
#   OrgFS path rule; a release without that rule can still change or remove the
#   document, so the path owner's runtime puts it back.
# - Explicit withdrawal of a verified Agent copy journals the blank version before
#   conditional removal. Repair only clears a document another member wrote.
#   The caller confirms that it still holds the Agent between learning a version
#   and each conditional write: another device of the owner shares the node.
#   Repair leaves an undecodable sole-writer document in place because another
#   device of the same owner may have written it with a newer release.
# - Authors cannot be taken out of a document, so it is emptied, removed and
#   created again.  Two devices of one owner may do that at the same time and
#   leave two documents under one name: every device keeps the same one
#   (``copy_rank``) and removes the others. Recheck the remaining versions before
#   each removal. Only the target version is checked inside the storage command.
#   Only a holder or version change before the first mutation allows an immediate
#   retry. A failed request or unreadable duplicate keeps the growing delay.
# - The runtime sends only held Agent cells for repair. A failed Agent listing
#   defers the space. An unknown settlement defers only that cell in the space.
# - The one authority device of an org keeps its org cell: a differing copy, even
#   one the owner wrote, is written over at a higher revision, with the same
#   growing delay as a repair.  With several authority devices, or none, another
#   of the owner's devices may have made the change, so the copy is adopted.
# - An authority status that cannot be read is asked for again after
#   ``UNREAD_DELAY_S``, because each question may wait for the sidecar.
# - An older release on another of the owner's devices may write the older layout
#   again after it was removed; the removal then waits longer each time.
# - Directories can double in the same way.  Each owner moves its own documents
#   into the directory every device puts first and removes its own empty spares;
#   the space owner removes empty spares of the shared directories.  Documents
#   under other names are left alone, so a spare holding one stays, which does
#   not stop reads or writes.
# - A copy marked retired counts only with evidence from the owner that the org
#   was deleted: ``directory/org.json``, written by the owner alone, says
#   ``deleted``.  Deletion writes that marker before it retires the cell, but
#   each document and the directory tree arrive separately, so for a while the
#   retired cell can stand next to an older marker.  A marker with another state
#   therefore disproves the retirement only after both stayed as they are for
#   ``DISPROOF_AFTER_S``; a marker that cannot be read decides nothing.
# - Document authors name the owner, not one of the owner's devices, and nothing
#   here proves who sent an update; that is #1748.
"""What a path owner does about its org and agent cell documents."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from mobe.core.domain.cells.codec import decode
from mobe.core.domain.cells.ports import CellDocumentState
from mobe.core.domain.cells.runtime.layout import CELLS_ROOT, owner_directory
from mobe.core.domain.cells.runtime.mirror import copy_rank
from mobe.core.domain.cells.runtime.places import (
    ROOT,
    cell_documents,
    children,
    kind_directories,
    named_directories,
    writer_directories,
)
from mobe.core.runtime.ports import StorageError
from mobe.identity import ORG_META_DOC

FIRST_DELAY_S = 5.0
MAX_DELAY_S = 600.0
DISPROOF_AFTER_S = 600.0
UNREAD_DELAY_S = 15.0


def _blank(fs: Any, space_id: str, node: str, version: str) -> Any:
    return fs.write_text(space_id, node, "{}", expect_version=version)


def withdraw_document(
    fs: Any, space_id: str, node_id: str, version: str, *,
    blank: bool, record_blank: Callable[[str], None], confirm: Callable[[], bool],
) -> bool:
    """Withdraw one verified version. False means the holder was not confirmed."""
    node = f"id:{node_id}"
    if not confirm():
        return False
    if not blank:
        version = str(_blank(fs, space_id, node, version).version)
    record_blank(version)
    if not confirm():
        return False
    fs.remove(space_id, node, expect_version=version)
    return True


class CellDocuments:
    """Checks and clears the documents at a cell's path, for the path's owner."""

    def __init__(
        self, fs: Any, writer: str, sole_authority: Callable[[str], bool | None] = lambda _tailnet: False,
        *, monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._sole_authority = sole_authority
        self._fs = fs
        self._writer = writer
        self._monotonic = monotonic
        self._settled: dict[tuple[str, str], tuple[Any, ...]] = {}
        self._delays: dict[tuple[str, str], tuple[float, float]] = {}
        self._doubts: dict[str, tuple[str, float]] = {}
        self._unread: dict[str, float] = {}

    def deleted(self, space_id: str) -> bool | None:
        """Whether the owner recorded the org's deletion; None when that is unknown."""

        try:
            state = json.loads(self._fs.read_text(space_id, ORG_META_DOC)[0])["state"]
            authors = tuple(self._fs.document_authors(space_id, ORG_META_DOC))
        except (StorageError, ValueError, KeyError, TypeError):
            return None
        if authors != (self._writer,) or not isinstance(state, str):
            return None
        return state == "deleted"

    def retirement(self, space_id: str, version: str) -> bool | None:
        """Whether the retired copy at *version* follows the org's deletion; None to wait."""

        deleted = self.deleted(space_id)
        if deleted is not False:
            self._doubts.pop(space_id, None)
            return deleted
        now = self._monotonic()
        seen, since = self._doubts.get(space_id, ("", now))
        if seen != version:
            self._doubts[space_id] = (version, now)
            return None
        return False if now - since >= DISPROOF_AFTER_S else None

    def tend(
        self, space_id: str, kind: str, cell_ids: Sequence[str],
        allow_repair: Callable[[str], bool] | None = None,
        on_error: Callable[[str, str], None] | None = None,
    ) -> Mapping[str, CellDocumentState]:
        """Clear what other members wrote at the cells' paths and say what is left there."""

        unknown: dict[str, CellDocumentState] = {cell_id: "unknown" for cell_id in cell_ids}
        owner = next(
            (space.owner for space in self._fs.spaces() if space.space_id == space_id), None
        )
        if owner is None or (kind == "org" and owner != self._writer):
            return unknown
        try:
            directories = writer_directories(self._fs, space_id, kind, owner, self._writer)
            rows = cell_documents(self._fs, space_id, directories)
            kept = {
                str(row.node_id) for row in children(self._fs, space_id, directories[0])
            } if len(directories) > 1 else set()
        except StorageError:
            if kind == "agent":
                raise
            return unknown
        states: dict[str, CellDocumentState] = {}
        for cell_id in cell_ids:
            try:
                states[cell_id] = self._settle(
                    space_id, cell_id, rows.get(cell_id, []), directories, kept, allow_repair
                )
            except Exception as error:
                if on_error is None:
                    raise
                on_error(cell_id, type(error).__name__)
                states[cell_id] = "unknown"
        if states and all(state == "unknown" for state in states.values()):
            return states
        try:
            self._tidy(space_id, kind, owner, states, allow_repair)
        except StorageError:
            pass
        return states

    def keeps(self, space_id: str, cell_id: str, tailnet_id: str) -> bool | None:
        """Whether this device's org cell stands against a differing copy; None to wait."""

        now = self._monotonic()
        if now < self._unread.get(tailnet_id, now):
            return None
        sole = self._sole_authority(tailnet_id)
        if sole is None:
            self._unread[tailnet_id] = now + UNREAD_DELAY_S
        if not sole:
            return sole
        return True if self._due((space_id, cell_id)) else None

    def drop_old(
        self,
        space_id: str,
        cell_id: str,
        node_id: str,
        version: str,
        confirm: Callable[[], bool] | None = None,
    ) -> bool | None:
        """Remove the compared legacy version. None means it is too soon."""
        key = (space_id, f"old:{cell_id}")
        if not self._due(key):
            return None
        try:
            if confirm is not None and not confirm():
                self._delays.pop(key, None)
                return False
            self._fs.remove(space_id, f"id:{node_id}", expect_version=version)
        except (StorageError, OSError):
            return False
        return True

    def _settle(
        self, space_id: str, cell_id: str, rows: list[Any], directories: list[str], kept: set[str],
        allow_repair: Callable[[str], bool] | None,
    ) -> CellDocumentState:
        key = (space_id, cell_id)
        shape = (*directories, *sorted((str(row.node_id), str(row.version)) for row in rows))
        if rows and self._settled.get(key) == shape:
            return "present"
        self._settled.pop(key, None)

        def confirm() -> bool:
            return allow_repair is None or allow_repair(cell_id)

        try:
            foreign = [row for row in rows if self._foreign(space_id, row)]
            own = [row for row in rows if row not in foreign]
            if not foreign and len(own) == 1:
                if len(directories) > 1 and str(own[0].node_id) not in kept:
                    node = f"id:{own[0].node_id}"
                    if (
                        self._fs.stat(space_id, node).version != own[0].version
                        or not confirm()
                    ):
                        return "unknown"
                    self._fs.move(space_id, node, directories[0])
                self._settled[key] = shape
                return "present"
            if not confirm() or not self._due(key):
                return "unknown"
            attempted = False

            def before_change() -> bool:
                nonlocal attempted
                if not confirm():
                    return False
                attempted = True
                return True

            for row in foreign:
                if (
                    allow_repair is not None
                    and row.kind == "dir"
                    and children(self._fs, space_id, f"id:{row.node_id}")
                ):
                    return "unknown"
                if not self._clear(space_id, row, before_change):
                    if not attempted:
                        self._delays.pop(key, None)
                    return "unknown"
            if len(own) > 1 and not self._keep_one(space_id, own, before_change):
                if not attempted and allow_repair is not None:
                    self._delays.pop(key, None)
                return "unknown"
        except StorageError:
            return "unknown"
        return "present" if own else "missing"

    def _tidy(
        self,
        space_id: str,
        kind: str,
        owner: str,
        states: Mapping[str, CellDocumentState],
        allow_repair: Callable[[str], bool] | None,
    ) -> None:
        """Require a live holder for shared work and every affected Agent for a move."""
        fs, writer = self._fs, self._writer

        def confirmed(directory: str | None = None) -> bool:
            if allow_repair is None:
                return True
            if directory is not None:
                affected = cell_documents(fs, space_id, [directory])
                if affected:
                    return all(
                        states.get(cid, "unknown") != "unknown" and allow_repair(cid)
                        for cid in affected
                    )
            return any(
                state != "unknown" and allow_repair(cid)
                for cid, state in states.items()
            )

        roots = named_directories(fs, space_id, [ROOT], CELLS_ROOT, owner)
        spares: list[str] = []
        if kind == "agent":
            kinds = kind_directories(fs, space_id, kind, owner)
            name = owner_directory(writer)
            mine = named_directories(fs, space_id, kinds, name, writer)
            if (
                len(kinds) > 1
                and mine
                and not named_directories(fs, space_id, kinds[:1], name, writer)
                and confirmed(mine[0])
            ):
                fs.move(space_id, mine[0], kinds[0])
            spares += mine[1:]
        if owner == writer:
            for shared in ("agent", "org"):
                if (
                    len(roots) > 1
                    and not named_directories(fs, space_id, roots[:1], shared, owner)
                    and confirmed()
                ):
                    fs.mkdir(space_id, f"{roots[0]}/{shared}")
                spares += kind_directories(fs, space_id, shared, owner)[1:]
            spares += roots[1:]
        for spare in spares:
            version = fs.stat(space_id, spare).version
            if not children(fs, space_id, spare) and confirmed():
                fs.remove(space_id, spare, expect_version=version)

    def _foreign(self, space_id: str, row: Any) -> bool:
        if row.kind != "doc":
            return row.modified_by != self._writer
        authors = self._fs.document_authors(space_id, f"id:{row.node_id}")
        return any(author != self._writer for author in authors)

    def _clear(self, space_id: str, row: Any, confirm: Callable[[], bool]) -> bool:
        node = f"id:{row.node_id}"
        version = str(row.version)
        if row.kind == "doc":
            if not confirm():
                return False
            try:
                version = str(_blank(self._fs, space_id, node, version).version)
            except StorageError as error:
                if error.code != "invalid-argument":
                    raise
        if not confirm():
            return False
        self._fs.remove(space_id, node, expect_version=version)
        return True

    def _keep_one(
        self, space_id: str, rows: list[Any], confirm: Callable[[], bool]
    ) -> bool:
        ranked = []
        versions = {}
        for row in rows:
            node = f"id:{row.node_id}"
            content, version = self._fs.read_text(space_id, node)
            if version != row.version:
                return False
            if content.strip() == "{}":
                continue
            versions[node] = version
            ranked.append((copy_rank(decode(content), str(row.node_id)), node))
        for _rank, node in sorted(ranked)[:-1]:
            if any(
                self._fs.stat(space_id, ref).version != version
                for ref, version in versions.items()
            ):
                return False
            if not confirm():
                return False
            self._fs.remove(space_id, node, expect_version=versions[node])
            del versions[node]
        return True

    def _due(self, key: tuple[str, str]) -> bool:
        """Repairs of one document wait twice as long each time they repeat."""

        now = self._monotonic()
        last, delay = self._delays.get(key, (now, 0.0))
        if now - last < delay:
            return False
        if now - last > 2 * MAX_DELAY_S:
            delay = 0.0
        self._delays[key] = (now, min(max(FIRST_DELAY_S, 2 * delay), MAX_DELAY_S))
        return True


__all__ = ["CellDocuments", "DISPROOF_AFTER_S", "FIRST_DELAY_S", "MAX_DELAY_S", "UNREAD_DELAY_S"]
