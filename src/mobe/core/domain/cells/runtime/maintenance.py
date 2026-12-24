"""Maintain the local authority's organization and Agent cell documents."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mobe.core.domain.cells.model import Cell
    from mobe.core.domain.cells.runtime.service import CellRuntime


def tend_documents(rt: CellRuntime) -> None:
    """Write back this owner's cells whose document is gone or not the owner's."""

    documents = rt._documents
    if documents is None:
        return
    with rt._lock:
        held = [
            cell
            for kind in ("org", "agent")
            for cell in rt._index.of_kind(kind)
            if cell.authority == rt._authority and not (kind == "agent" and cell.retired)
        ]
    places: dict[tuple[str, str], dict[str, Cell]] = {}
    for cell in held:
        if cell.kind == "agent" and rt._agents is not None:
            for space in rt._agents.repair_spaces(cell):
                places.setdefault((space.space_id, cell.kind), {})[cell.cell_id] = cell
            continue
        for space_id in rt._cache.copies(cell.cell_id):
            if cell.kind == "agent" or space_id == cell.param("org.directorySpace"):
                places.setdefault((space_id, cell.kind), {})[cell.cell_id] = cell
    for (space_id, kind), cells in places.items():
        try:
            agents = rt._agents if kind == "agent" else None
            states = documents.tend(
                space_id,
                kind,
                tuple(cells),
                (lambda cid: agents.allow_repair(cells[cid], space_id))
                if agents
                else None,
                lambda cid, error: rt._log(
                    "warn",
                    "cell.settle_failed",
                    space=space_id,
                    cell=cid,
                    errorType=error,
                ),
            )
        except Exception as error:
            rt._log(
                "warn",
                "cell.tend_failed",
                space=space_id,
                kind=kind,
                errorType=type(error).__name__,
            )
            if kind == "agent" and rt._agents is not None:
                rt._agents.unreadable.add(space_id)
            continue
        for cell_id, state in states.items():
            if kind == "agent" and rt._agents is not None:
                if state == "unknown":
                    rt._agents.deferred.add((cell_id, space_id))
                if state == "missing":
                    rt._agents.missing(cells[cell_id], space_id)
                continue
            if state != "missing" or (kind == "org" and documents.deleted(space_id)):
                continue
            with rt._lock:
                if rt._cells.get(cell_id) is not cells[cell_id]:
                    continue
                rt._cache.drop_copy(cell_id, space_id)
                rt._cache.put(cells[cell_id], dirty=True)
                rt._dirty.add(cell_id)
            rt._log(
                "warn" if kind == "org" else "info",
                f"cell.{kind}_document_restored",
                cell=cell_id,
                space=space_id,
            )
