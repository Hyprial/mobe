# Decision notes (#1689):
# - Ordinary node ids are random, so two devices that create the same path before
#   they sync leave two nodes there, and any call that names the path then fails
#   with ``ambiguous-path``.  Cell documents are therefore found by walking down
#   from the root by node id, through every directory with the right name.
# - Every device puts the same directory first: one its rightful writer made,
#   then the smallest node id.  New documents go there and spare ones move there.
# - The walk reads the tree only, never a document.
"""Where the documents of one cell kind are in a space, found by node id."""

from __future__ import annotations

from typing import Any

from mobe.core.domain.cells.runtime.layout import CELLS_ROOT, cell_id_from_filename, owner_directory

ROOT = "id:root"


def children(fs: Any, space_id: str, parent: str) -> tuple[Any, ...]:
    return tuple(row for row in fs.listdir(space_id, parent) if not row.deleted)


def named_directories(fs: Any, space_id: str, parents: list[str], name: str, writer: str) -> list[str]:
    """Node references of the directories called *name* in *parents*, the kept one first."""

    found = [
        ((depth, row.modified_by != writer, str(row.node_id)), f"id:{row.node_id}")
        for depth, parent in enumerate(parents)
        for row in children(fs, space_id, parent)
        if row.kind == "dir" and row.name == name
    ]
    return [node for _rank, node in sorted(found)]


def kind_directories(fs: Any, space_id: str, kind: str, space_owner: str) -> list[str]:
    roots = named_directories(fs, space_id, [ROOT], CELLS_ROOT, space_owner)
    return named_directories(fs, space_id, roots, kind, space_owner)


def writer_directories(fs: Any, space_id: str, kind: str, space_owner: str, writer: str) -> list[str]:
    """The directories in which *writer* keeps its *kind* documents, the kept one first."""

    kinds = kind_directories(fs, space_id, kind, space_owner)
    if kind != "agent":
        return kinds
    return named_directories(fs, space_id, kinds, owner_directory(writer), writer)


def make_writer_directory(fs: Any, space_id: str, kind: str, space_owner: str, writer: str) -> str:
    """The directory new *kind* documents of *writer* go to, created when it is missing."""

    parents = [ROOT]
    steps = [(CELLS_ROOT, space_owner), (kind, space_owner)]
    if kind == "agent":
        steps.append((owner_directory(writer), writer))
    for name, maker in steps:
        found = named_directories(fs, space_id, parents, name, maker)
        parents = found or [f"id:{fs.mkdir(space_id, f'{parents[0]}/{name}').node_id}"]
    return parents[0]


def cell_documents(fs: Any, space_id: str, directories: list[str]) -> dict[str, list[Any]]:
    """The live document rows in *directories* by the cell id their name gives."""

    found: dict[str, list[Any]] = {}
    for directory in directories:
        for row in children(fs, space_id, directory):
            cell_id = cell_id_from_filename(row.name)
            if cell_id is not None:
                found.setdefault(cell_id, []).append(row)
    return found


__all__ = [
    "ROOT",
    "cell_documents",
    "children",
    "kind_directories",
    "make_writer_directory",
    "named_directories",
    "writer_directories",
]
