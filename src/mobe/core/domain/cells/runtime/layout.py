"""OrgFS placement of cell documents: ``cells/<kind>/`` in a directory space (plan §3).

- Agent cells are at ``cells/agent/<owner>/<c.id>.json`` since #1689, so that
  the path says who may write them.  ``<owner>`` is the user name as in
  ``directory/devices/<owner>/``.  ``cells/agent/<c.id>.json`` is where older
  releases write them.

Decision notes (phase A, S3):

- One document per cell, named by its id under a per-kind directory, in
  every space its scope maps to.  The conversation record segments S6 keeps
  under ``cells/conversation/<c.id>/`` live in the same owner-home space;
  ``conversation`` is a storage category there, not a cell kind.
- Kinds are discovered by listing their directory.
"""

from __future__ import annotations

from mobe.kernel import is_cell_id_segment, parse_user_uri

CELLS_ROOT = "cells"
_SUFFIX = ".json"


def kind_directory(kind: str) -> str:
    return f"{CELLS_ROOT}/{kind}"


def cell_filename(cell_id: str) -> str:
    return f"{cell_id}{_SUFFIX}"


def owner_directory(writer: str) -> str:
    """The directory name of *writer* (``user:<username>``) below ``cells/agent``."""

    name = parse_user_uri(writer)
    if name is None:
        raise ValueError(f"{writer!r} is not a user")
    return name


def cell_path(kind: str, cell_id: str, writer: str | None = None) -> str:
    """The path of one cell document; *writer* gives the current place of an agent cell."""

    owner = f"/{owner_directory(writer)}" if kind == "agent" and writer is not None else ""
    return f"{kind_directory(kind)}{owner}/{cell_filename(cell_id)}"


def cell_id_from_filename(name: str) -> str | None:
    """The cell id a directory entry names, or None for any other file."""

    if not name.endswith(_SUFFIX):
        return None
    candidate = name[: -len(_SUFFIX)]
    return candidate if is_cell_id_segment(candidate) else None


__all__ = [
    "CELLS_ROOT",
    "cell_filename",
    "cell_id_from_filename",
    "cell_path",
    "kind_directory",
    "owner_directory",
]
