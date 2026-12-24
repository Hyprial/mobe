"""Move what belongs to the Cell itself: its files, its keys and its records.

Every file of the home that no other part claims is the Cell's. The other parts are
given by the composition root; this layer knows none of them.

A name another part would claim is only recognised once the file exists, because the
parts look at the home. ``land`` then removes such a file again and fails. The names
this layer keeps on the old device are refused before anything is written.

Nothing here registers the agent, publishes its Cell or writes a store of the device.
Messages and conversation texts are not touched either.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from mobe.core.runtime.ports.interface import (
    Fate, FileKind, MoveError, MoveFile, MovePart, MovingCell, Owned, Problem, entries, leads_outside,
    made_entry, read_inner, remove_entries, write_entries,
)
from mobe.kernel import write_private_file_atomic

from ..kinds.org.interface import TRANSFER_EXCLUSIONS_RELPATH, export_agent_exclusions_bytes
from . import keys, records
from .files import Whose, login_place, whose

if TYPE_CHECKING:
    from ..kinds.agent.interface import Agent, AgentRegistry
    from ..model import Cell

_MADE = (records.RECORDS, TRANSFER_EXCLUSIONS_RELPATH)


class CellMovePart:
    def __init__(self, mobe_home: Path, registry: AgentRegistry, read_cell: Callable[[str], Cell | None],
                 others: Iterable[MovePart]) -> None:
        self._mobe_home, self._registry, self._read_cell, self._others = mobe_home, registry, read_cell, tuple(others)

    def check(self, cell: MovingCell) -> tuple[Problem, ...]:
        try:
            agent, _ = self._stored(cell)
            logins, kept = self._logins(cell), keys.stored(cell.home)
            problems = [Problem("The main agent of a device cannot be moved")] if agent.is_main else []
            problems += [Problem(f"The key {name} has a name that is no longer allowed; remove it")
                         for name in keys.not_storable(kept, logins)]
            problems += [Problem(f"Not carried: the login {name} in the key store", blocks=False)
                         for name in kept if name in logins]
            if keys.has_history(cell.home):
                problems.append(Problem("Not carried: the history of the key store", blocks=False))
            problems += records.notices(cell, agent, self._registry, logins)
            named = set()
            for item, kind in self._files(cell):
                path, owner = cell.home / item.name, whose(item.name)
                if item.fate is Fate.CARRIED and kind is FileKind.FILE and not os.access(path, os.R_OK):
                    problems.append(Problem(f"Cannot read {path}"))
                if item.fate is Fate.SKIPPED or (item.fate is Fate.STAYS and owner not in (Whose.HARNESS, Whose.DEVICE)):
                    named.add(f"Not carried: {item.name}")
                elif kind is not FileKind.FOLDER and owner in (Whose.HARNESS, Whose.UNKNOWN):
                    place = "/".join(item.name.split("/")[:6 if owner is Whose.HARNESS else 4])
                    named.add(f"Not carried: {place}" if owner is Whose.HARNESS else f"Carried, but its program is not known: {place}")
                elif kind is not FileKind.FOLDER and (login := login_place(item.name)) is not None:
                    named.add(f"Carried, and may hold a login: {login}")
        except (OSError, MoveError) as error:
            return (Problem(str(error)),)
        return (*problems, *(Problem(message, blocks=False) for message in sorted(named)))

    def owns(self, cell: MovingCell) -> tuple[Owned, ...]:
        logins = self._logins(cell)
        kept = (Owned(name, Fate.CARRIED, secret=True) for name in keys.stored(cell.home) if name not in logins)
        return (*(item for item, _ in self._files(cell)), *kept)

    def export(self, cell: MovingCell) -> Iterator[MoveFile]:
        agent, document = self._stored(cell)
        logins = self._logins(cell)
        for item, _ in self._files(cell):
            if item.fate is Fate.CARRIED:
                yield read_inner(cell.home.resolve(), item.name)
        if (sent := keys.exported(cell.home, logins)) is not None:
            yield sent
        if (spaces := export_agent_exclusions_bytes(self._mobe_home, agent.agent_id, agent_home=cell.home)) is not None:
            yield made_entry(TRANSFER_EXCLUSIONS_RELPATH, spaces)
        yield made_entry(records.RECORDS, records.exported(cell, agent, document, self._registry, logins))

    def land(self, cell: MovingCell, files: Iterable[MoveFile]) -> None:
        if not cell.arriving:
            raise MoveError("A home lands only on the device it moves to")
        written = write_entries(cell.home, self._expected(cell, files))
        claimed = sorted(written - {item.name for item, _ in self._files(cell)})
        if claimed:
            remove_entries(cell.home, claimed)
            raise MoveError(f"Not of the Cell: {', '.join(claimed)}")
        if records.RECORDS not in written:
            raise MoveError("The records of the Cell did not arrive")
        place = cell.home / records.RECORDS
        write_private_file_atomic(place, records.corrected(cell, place.read_bytes()))

    def undo(self, cell: MovingCell) -> None:
        if not cell.arriving:
            raise MoveError("Only a landed home can be undone")
        remove_entries(cell.home, [item.name for item, _ in self._files(cell)])

    def _expected(self, cell: MovingCell, files: Iterable[MoveFile]) -> Iterator[MoveFile]:
        """Take the keys out of the stream before anything is written, and correct the links into the old home."""
        for item in files:
            if item.path == keys.KEYS:
                keys.land(cell.home, item)
            elif item.path not in _MADE and whose(item.path) in (Whose.HARNESS, Whose.DEVICE):
                raise MoveError(f"Not of the Cell: {item.path}")
            else:
                yield replace(item, target=cell.new_path(item.target) or item.target)

    def _stored(self, cell: MovingCell) -> tuple[Agent, Cell]:
        agent, document = self._registry.get_by_agent_id(cell.agent_id), self._read_cell(cell.cell_id)
        if agent is None or document is None or agent.cell_id != cell.cell_id:
            raise MoveError("The agent or its Cell document is not on this device")
        return agent, document

    def _logins(self, cell: MovingCell) -> frozenset[str]:
        return frozenset(item.name for part in self._others for item in part.owns(cell) if item.secret)

    def _files(self, cell: MovingCell) -> Iterator[tuple[Owned, FileKind | None]]:
        claimed = {item.name for part in self._others for item in part.owns(cell) if not item.secret}
        for name, kind in entries(cell.home):
            if name not in claimed:
                stays = whose(name) in (Whose.HARNESS, Whose.DEVICE) or (kind is FileKind.LINK and leads_outside(cell.home, name))
                yield Owned(name, Fate.SKIPPED if kind is None else Fate.STAYS if stays else Fate.CARRIED), kind
