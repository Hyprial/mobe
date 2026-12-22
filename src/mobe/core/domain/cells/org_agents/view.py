# Decision notes (#1686):
# - Cells of other owners stay in this view.  They never enter
#   ``CellRuntime.index()``, so adapter routes and send targets do not change.
# - A document is remembered as it was read, with its authors.  When only the
#   bindings change, the space is verified again without reading a document.
# - ``cells/agent/<owner>/`` counts only for that owner.  One owner's verified
#   document there replaces the same owner's document in the older layout.
# - ``{}`` written by the path's writer alone is a withdrawn cell: neither a row
#   nor a problem.
# - Two owners that claim one agent id are both left out; a retirement counts
#   only against the same owner's own row.
"""The agents of every organization space, verified, in memory only."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from mobe.core.domain.cells.codec import decode, verify
from mobe.core.domain.cells.model import Cell, CellError
from mobe.core.domain.cells.org_agents.bindings import OrgBindings, SpaceBinding
from mobe.core.domain.cells.ports import SpaceRef
from mobe.core.domain.cells.runtime.layout import cell_id_from_filename
from mobe.core.domain.cells.runtime.mirror import copy_rank
from mobe.core.domain.cells.runtime.places import children, kind_directories
from mobe.core.domain.cells.structure import parse_structure
from mobe.core.runtime.ports import StorageError
from mobe.kernel import (
    canonical_user_uri, is_agent_id_segment, is_identity_id_segment, member_actor_parts, member_actor_uri, parse_agent_uri,
)

_WITHDRAWN = "{}"


@dataclass(frozen=True, slots=True)
class AgentCell:
    """One verified agent cell, live or retired."""

    agent_id: str
    writer: str
    cell: Cell
    atomic_json: bool

    def named_harness_entry(self) -> str | None:
        """Recognize only the one declared entry alongside any canonical URI members."""
        structure = parse_structure(self.cell)
        name = structure.entry
        if (not name or structure.problems or not name.isprintable() or name.strip() != name
                or ":" in name or "@" in name or is_identity_id_segment(name)):
            return None
        if "cell.entry" not in self.cell.params and name not in self.cell.param("cell.members", {}):
            return None
        names = [member.name for member in structure.harness_members if parse_agent_uri(member.name) is None]
        if names != [name] or member_actor_parts(member_actor_uri(self.agent_id, name)) != (self.agent_id, name):
            return None
        return name


@dataclass(frozen=True, slots=True)
class SpaceAgents:
    """What the agent cells of one space say.

    ``failed`` means that the space could not be read and nothing is known.
    ``unverified`` counts documents that arrived and may not be trusted,
    ``missing`` those whose content has not arrived.
    """

    binding: SpaceBinding = SpaceBinding()
    cells: tuple[AgentCell, ...] = ()
    ambiguous: frozenset[str] = frozenset()
    unverified: int = 0
    missing: int = 0
    failed: bool = False
    incomplete_writers: frozenset[str | None] = frozenset()

    def incomplete_for(self, writers: set[str]) -> bool:
        """Whether any incomplete document belongs to a current or unknown writer."""

        if self.incomplete_writers:
            return None in self.incomplete_writers or not self.incomplete_writers.isdisjoint(writers)
        return bool(self.unverified or self.missing)


@dataclass(frozen=True, slots=True)
class _Place:
    node_id: str
    version: str
    cell_id: str
    owner: str | None


@dataclass(frozen=True, slots=True)
class _Document:
    version: str
    cell: Cell | None
    withdrawn: bool
    authors: tuple[str, ...]
    atomic_json: bool


class OrgAgentView:
    """Refreshed on the cell runtime's thread, read from any thread."""

    def __init__(self, fs: Any, bindings: OrgBindings, *, logger: Callable[..., None] | None = None) -> None:
        self._fs = fs
        self._bindings = bindings
        self._logger = logger
        self._documents: dict[str, dict[str, _Document]] = {}
        self._published: MappingProxyType[str, SpaceAgents] | None = MappingProxyType({})

    def agents(self, space_id: str) -> SpaceAgents | None:
        """The agents of one space, or None before its first scan."""

        published = self._published
        return SpaceAgents(failed=True) if published is None else published.get(space_id)

    def mark_failed(self) -> None:
        """Publish an unavailable view when the pass could not refresh it."""

        self._published = None

    def refresh(self, spaces: Iterable[SpaceRef]) -> None:
        found: dict[str, SpaceAgents] = {}
        for space in spaces:
            if space.role != "org":
                continue
            try:
                found[space.space_id] = self._scan(space)
            except Exception as error:  # noqa: BLE001 - one space never blocks the others, and a failed one lists nobody
                found[space.space_id] = SpaceAgents(failed=True)
                self._log("warn", "cell.org_agents_failed", space=space.space_id,
                          errorType=type(error).__name__)
        self._bindings.keep_only(found)
        for space_id in self._documents.keys() - found.keys():
            del self._documents[space_id]
        self._published = MappingProxyType(found)

    def _scan(self, space: SpaceRef) -> SpaceAgents:
        binding = self._bindings.resolve(space)
        known = self._documents.get(space.space_id, {})
        places = tuple(self._places(space))
        documents: dict[str, _Document] = {}
        self._documents[space.space_id] = documents
        for place in places:
            held = known.get(place.node_id)
            document = held if held is not None and held.version == place.version else self._read(space, place)
            if document is not None:
                documents[place.node_id] = document
        current: dict[tuple[str, str], list[tuple[str, AgentCell]]] = {}
        old: dict[tuple[str, str], list[tuple[str, AgentCell]]] = {}
        unverified = 0
        incomplete_writers: set[str | None] = set()
        for place in places:
            document = documents.get(place.node_id)
            if document is None:
                incomplete_writers.add(place.owner)
                continue
            if document.withdrawn:
                writers = set(document.authors)
                if len(writers) == 1 and place.owner in (None, *writers):
                    continue
            row = self._verified(space, place, document, binding)
            if row is None:
                unverified += 1
                incomplete_writers.update((place.owner,) if place.owner else document.authors or (None,))
                continue
            layout = old if place.owner is None else current
            layout.setdefault((row.writer, row.agent_id), []).append((place.node_id, row))
        chosen = [
            max(rows, key=lambda item: copy_rank(item[1].cell, item[0]))[1]
            for rows in {**old, **current}.values()
        ]
        live = Counter(row.agent_id for row in chosen if not row.cell.retired)
        return SpaceAgents(
            binding,
            tuple(sorted(chosen, key=lambda row: (row.agent_id, row.writer))),
            frozenset(agent_id for agent_id, owners in live.items() if owners > 1),
            unverified,
            len(places) - len(documents),
            incomplete_writers=frozenset(incomplete_writers),
        )

    def _places(self, space: SpaceRef) -> Iterator[_Place]:
        for directory in kind_directories(self._fs, space.space_id, "agent", space.owner):
            for row in children(self._fs, space.space_id, directory):
                if row.kind != "dir":
                    yield from _document_place(row, None)
                    continue
                try:
                    owner = canonical_user_uri(row.name)
                except ValueError:
                    continue
                for entry in children(self._fs, space.space_id, f"id:{row.node_id}"):
                    yield from _document_place(entry, owner)

    def _read(self, space: SpaceRef, place: _Place) -> _Document | None:
        node = f"id:{place.node_id}"
        try:
            snapshot = self._fs.read_text_snapshot(space.space_id, node)
            authors = tuple(self._fs.document_authors(space.space_id, node))
        except StorageError:
            return None
        withdrawn = snapshot.content.strip() == _WITHDRAWN
        try:
            cell = None if withdrawn else decode(snapshot.content)
        except CellError:
            cell = None
        return _Document(str(snapshot.version), cell, withdrawn, authors, snapshot.atomic_json)

    @staticmethod
    def _verified(
        space: SpaceRef, place: _Place, document: _Document, binding: SpaceBinding
    ) -> AgentCell | None:
        cell = document.cell
        if cell is None or cell.binding.type != "subject" or not is_agent_id_segment(cell.binding.value):
            return None
        if verify(
            cell, authors=document.authors, space_owner=space.owner, writer_of=binding.writer_of,
            kind="agent", cell_id=place.cell_id, space_role=space.role, space_org=space.org,
        ) is not None:
            return None
        writer = binding.writer_of(cell.authority)
        if writer is None or place.owner not in (None, writer):
            return None
        return AgentCell(cell.binding.value, writer, cell, document.atomic_json)

    def _log(self, level: str, event: str, **fields: Any) -> None:
        if self._logger is None:
            return
        try:
            self._logger(level, "cells", event, **fields)
        except Exception:  # noqa: BLE001 - logging never breaks a read
            pass


def _document_place(row: Any, owner: str | None) -> Iterator[_Place]:
    cell_id = cell_id_from_filename(row.name)
    if row.kind == "doc" and cell_id is not None:
        yield _Place(str(row.node_id), str(row.version), cell_id, owner)


__all__ = ["AgentCell", "OrgAgentView", "SpaceAgents"]
