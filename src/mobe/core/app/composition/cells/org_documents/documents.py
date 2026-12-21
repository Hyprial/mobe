# Decision notes (#1747):
# - The org cell document belongs to the space owner.  Other members' local
#   writes are refused by the OrgFS path rule; a release without that rule can
#   still change or remove the document, so the owner's runtime puts it back.
# - Only a document another member wrote is removed.  One that only the owner
#   wrote stays, even when this release cannot decode it: a newer release on
#   another of the owner's devices may have written it.
# - Authors cannot be taken out of a document, so it is emptied, removed and
#   created again.  Two owner devices may do that at the same time and leave
#   two documents under one name: every device keeps the one with the highest
#   (revision, updatedAtMs, text, node id) and removes the others.
# - A copy marked retired counts only with evidence from the owner that the org
#   was deleted: ``directory/org.json``, written by the owner alone, says
#   ``deleted``.  Deletion writes that marker before it retires the cell, but
#   each document and the directory tree arrive separately, so for a while the
#   retired cell can stand next to an older marker.  A marker with another state
#   therefore disproves the retirement only after both stayed as they are for
#   ``DISPROOF_AFTER_S``; a marker that cannot be read decides nothing.
# - Document authors name the owner, not one of the owner's devices, and nothing
#   here proves who sent an update; that is #1748.
"""The owner's view of the org cell document in its directory space."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from mobe.core.domain.cells.codec import decode, encode
from mobe.core.domain.cells.interface import cell_filename, kind_directory
from mobe.core.domain.cells.kinds.org.interface import ORG_META_DOC
from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.ports import OrgDocumentState
from mobe.core.edge.adapters.storage.replicated_spaces.interface import OrgFsError

FIRST_DELAY_S = 5.0
MAX_DELAY_S = 600.0
DISPROOF_AFTER_S = 600.0


class OrgCellDocuments:
    """Checks and clears the documents at an org cell's path, for its owner."""

    def __init__(
        self, fs: Any, writer: str, *, monotonic: Callable[[], float] = time.monotonic
    ) -> None:
        self._fs = fs
        self._writer = writer
        self._monotonic = monotonic
        self._settled: dict[tuple[str, str], tuple[tuple[str, str], ...]] = {}
        self._delays: dict[tuple[str, str], tuple[float, float]] = {}
        self._doubts: dict[str, tuple[str, float]] = {}

    def deleted(self, space_id: str) -> bool | None:
        """Whether the owner recorded the org's deletion; None when that is unknown."""

        try:
            state = json.loads(self._fs.read_text(space_id, ORG_META_DOC)[0])["state"]
            authors = tuple(self._fs.document_authors(space_id, ORG_META_DOC))
        except (OrgFsError, ValueError, KeyError, TypeError):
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

    def tend(self, space_id: str, cell_id: str) -> OrgDocumentState:
        """Clear what other members wrote at the cell's path and say what is left there."""

        key = (space_id, cell_id)
        if (space_id, self._writer) not in {
            (space.space_id, space.owner) for space in self._fs.spaces()
        }:
            return "unknown"
        try:
            rows = [
                row for row in self._fs.listdir(space_id, kind_directory("org"))
                if row.name == cell_filename(cell_id) and not row.deleted
            ]
        except OrgFsError as error:
            if error.code != "unknown-doc":
                return "unknown"
            rows = []
        shape = tuple(sorted((str(row.node_id), str(row.version)) for row in rows))
        if rows and self._settled.get(key) == shape:
            return "present"
        self._settled.pop(key, None)
        try:
            foreign = [row for row in rows if self._foreign(space_id, row)]
            own = [row for row in rows if row not in foreign]
            if not foreign and len(own) == 1:
                self._settled[key] = shape
                return "present"
            if not self._due(key):
                return "unknown"
            for row in foreign:
                self._clear(space_id, row)
            if len(own) > 1:
                self._keep_one(space_id, own)
        except (OrgFsError, CellError):
            return "unknown"
        return "present" if own else "missing"

    def _foreign(self, space_id: str, row: Any) -> bool:
        if row.kind != "doc":
            return row.modified_by != self._writer
        authors = self._fs.document_authors(space_id, f"id:{row.node_id}")
        return any(author != self._writer for author in authors)

    def _clear(self, space_id: str, row: Any) -> None:
        node = f"id:{row.node_id}"
        if row.kind == "doc":
            try:
                self._fs.write_text(space_id, node, "{}", expect_version=str(row.version))
            except OrgFsError as error:
                if error.code != "invalid-argument":
                    raise
        self._fs.remove(space_id, node)

    def _keep_one(self, space_id: str, rows: list[Any]) -> None:
        ranked = []
        for row in rows:
            cell = decode(self._fs.read_text(space_id, f"id:{row.node_id}")[0])
            ranked.append((cell.revision, cell.updated_at_ms, encode(cell), str(row.node_id)))
        for *_rank, node_id in sorted(ranked)[:-1]:
            self._fs.remove(space_id, f"id:{node_id}")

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


__all__ = ["DISPROOF_AFTER_S", "FIRST_DELAY_S", "MAX_DELAY_S", "OrgCellDocuments"]
