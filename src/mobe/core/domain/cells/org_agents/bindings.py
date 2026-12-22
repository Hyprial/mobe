# Decision notes (#1686):
# - A cell names its authority by uid, a document names its writer by user name.
#   Which name belongs to which uid is taken, per directory space, from the org
#   cell that only the space owner wrote; never from the document being checked.
# - Two valid org cells of one authority share one id and are resolved like any
#   doubled document (``copy_rank``).  Valid org cells of two authorities leave
#   the space without a binding, because neither can be preferred.
# - While no org cell passes, the last bindings that did are used and marked
#   ``carried``; they are stored, so that a restart does not lose them.  Current
#   membership is checked by the reader, so a removed member does not come back.
# - Only the tree is read while the org cell documents stay as they are.
"""Which user name writes for which cell authority in one organization's space."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal, Protocol

from mobe.core.domain.cells.codec import decode
from mobe.core.domain.cells.model import Cell, CellError
from mobe.core.domain.cells.ports import CellIdentity, SpaceRef
from mobe.core.domain.cells.runtime.mirror import copy_rank
from mobe.core.domain.cells.runtime.places import cell_documents, kind_directories
from mobe.core.runtime.ports import StorageError
from mobe.kernel import canonical_user_uri

BindingState = Literal["verified", "carried", "none"]


@dataclass(frozen=True, slots=True)
class SpaceBinding:
    """The writer of each authority in one space, and how that is known."""

    writers: Mapping[str, str] = field(default_factory=dict)
    state: BindingState = "none"
    reason: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "writers", MappingProxyType(dict(self.writers)))

    def writer_of(self, authority: str) -> str | None:
        return self.writers.get(authority)


class BindingStore(Protocol):
    def space_writers(self) -> Mapping[str, Mapping[str, str]]: ...

    def set_space_writers(self, space_id: str, writers: Mapping[str, str]) -> None: ...

    def drop_space_writers(self, space_id: str) -> None: ...


class OrgBindings:
    """Works out the bindings of each organization space from its org cell."""

    def __init__(
        self, fs: Any, identity: CellIdentity, store: BindingStore,
        *, logger: Callable[..., None] | None = None,
    ) -> None:
        self._fs = fs
        self._identity = identity
        self._store = store
        self._logger = logger
        self._verified: dict[str, dict[str, str]] = {
            space_id: dict(writers) for space_id, writers in store.space_writers().items()
        }
        self._known: dict[str, tuple[tuple[Any, ...], SpaceBinding]] = {}

    def resolve(self, space: SpaceRef) -> SpaceBinding:
        """The bindings of *space*; raises ``StorageError`` when its tree cannot be read."""

        rows = [
            row
            for documents in cell_documents(
                self._fs, space.space_id, kind_directories(self._fs, space.space_id, "org", space.owner)
            ).values()
            for row in documents if row.kind == "doc"
        ]
        shape = (space.owner, *sorted((str(row.node_id), str(row.version)) for row in rows))
        known = self._known.get(space.space_id)
        if known is not None and known[0] == shape:
            return known[1]
        cells, reason, complete = self._valid(space, rows)
        writers: dict[str, str] | None = None
        if len({cell.authority for _node, cell in cells}) > 1:
            binding = SpaceBinding(state="none", reason="several-authorities")
        elif cells:
            _node, cell = max(cells, key=lambda item: copy_rank(item[1], item[0]))
            writers = _writers(cell)
            binding = SpaceBinding(writers, "verified")
        elif space.space_id in self._verified:
            binding = SpaceBinding(self._verified[space.space_id], "carried", reason)
        else:
            binding = SpaceBinding(state="none", reason=reason)
        if writers is not None and self._verified.get(space.space_id) != writers:
            self._store.set_space_writers(space.space_id, writers)
            self._verified[space.space_id] = writers
        if complete:
            self._known[space.space_id] = (shape, binding)
        if known is None or known[1] != binding:
            self._log("info" if binding.state == "verified" else "warn", "cell.org_bindings",
                      space=space.space_id, state=binding.state, reason=binding.reason,
                      writers=len(binding.writers))
        return binding

    def keep_only(self, space_ids: Collection[str]) -> None:
        """Forget the spaces this device is no longer part of."""

        for space_id in self._verified.keys() - set(space_ids):
            self._store.drop_space_writers(space_id)
            del self._verified[space_id]
        for space_id in self._known.keys() - set(space_ids):
            del self._known[space_id]

    def _valid(self, space: SpaceRef, rows: list[Any]) -> tuple[list[tuple[str, Cell]], str, bool]:
        found: list[tuple[str, Cell]] = []
        reason, complete = "org-cell-missing", True
        for row in rows:
            node = f"id:{row.node_id}"
            try:
                cell = decode(self._fs.read_text_snapshot(space.space_id, node).content)
                authors = tuple(self._fs.document_authors(space.space_id, node))
            except CellError:
                reason = "org-cell-invalid"
                continue
            except StorageError:
                reason, complete = "org-cell-unreadable", False
                continue
            problem = self._problem(space, row, cell, authors)
            if problem is None:
                found.append((str(row.node_id), cell))
            else:
                reason = problem
        return found, reason, complete

    def _problem(self, space: SpaceRef, row: Any, cell: Cell, authors: tuple[str, ...]) -> str | None:
        if set(authors) != {space.owner}:
            return "org-cell-author"
        if cell.kind != "org" or row.name != f"{cell.cell_id}.json" or cell.param("org.directorySpace") != space.space_id:
            return "org-cell-other-space"
        if cell.retired:
            return "org-cell-retired"
        if cell.param("org.issuer") != self._identity.issuer:
            return "org-cell-issuer"
        writers = _writers(cell)
        if writers.get(cell.authority) != space.owner:
            return "org-cell-owner"
        mine = self._identity
        if any((authority == mine.authority) != (writer == mine.writer) for authority, writer in writers.items()):
            return "org-cell-local-identity"
        return None

    def _log(self, level: str, event: str, **fields: Any) -> None:
        if self._logger is None:
            return
        try:
            self._logger(level, "cells", event, **fields)
        except Exception:  # noqa: BLE001 - logging never breaks a read
            pass


def _writers(cell: Cell) -> dict[str, str]:
    return {
        canonical_user_uri(uid): canonical_user_uri(entry["username"])
        for uid, entry in cell.param("org.members").items()
    }


__all__ = ["BindingState", "BindingStore", "OrgBindings", "SpaceBinding"]
