"""Move the routines an agent carries out, as one file in the new home.

The request that adds a routine can create its agent, and a stored routine names an
agent this device does not have yet. So landing only leaves the file, corrected and
checked for names that are taken. The step that registers the
agent adds the routines.

The service has no way to take over what already happened: runs in progress, cycles,
outcomes and the next time stay behind, and ``check`` names the routines that have any.
A routine starts its schedule anew.

Whether a routine is enabled is sent as it is stored at that moment. A caller that
paused the routines first has to remember which ones it paused.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator
from typing import TYPE_CHECKING

from mobe.core.runtime.ports.interface import (
    Fate, MoveError, MoveFile, MovingCell, Owned, Problem, made_entry, remove_entries, write_entries,
)
from mobe.kernel import write_private_file_atomic

from .storage.agent_uris import rewritten_routine

if TYPE_CHECKING:
    from .execution.service import RoutineService

LANDED_ROUTINES = "state/arrived/routines.json"
_HISTORY = ("outcomes", "inFlight", "scheduleEvents")


class RoutineMovePart:
    """``address_of`` answers the address of an agent ID on this device."""

    def __init__(self, service: RoutineService, address_of: Callable[[str], str | None]) -> None:
        self._service, self._address_of = service, address_of

    def check(self, cell: MovingCell) -> tuple[Problem, ...]:
        try:
            address, own = self._own(cell)
        except MoveError as error:
            return (Problem(str(error)),)
        others = [self._service.export(name=item["name"]) for item in self._service.list()["routines"] if item["name"] not in own]
        problems = [Problem(f"Routine {row['name']} stays and names {address}, which will not answer here any more", blocks=False)
                    for row in others if rewritten_routine(row["yaml"], {address: "moved"}.get) != row["yaml"]]
        past = [name for name in own if any(map(self._service.status(name=name).get, _HISTORY))]
        if past:
            problems.append(Problem(f"Not carried: the history of the routines {', '.join(past)}", blocks=False))
        return tuple(problems)

    def owns(self, cell: MovingCell) -> tuple[Owned, ...]:
        return (Owned(LANDED_ROUTINES, Fate.STAYS),) if (cell.home / LANDED_ROUTINES).is_file() else ()

    def export(self, cell: MovingCell) -> Iterator[MoveFile]:
        _, own = self._own(cell)
        yield made_entry(LANDED_ROUTINES, json.dumps([self._service.export(name=name) for name in own]).encode())

    def land(self, cell: MovingCell, files: Iterable[MoveFile]) -> None:
        if not cell.arriving:
            raise MoveError("Routines land only on the device the agent moves to")
        if not write_entries(cell.home, self._expected(files)):
            raise MoveError(f"{LANDED_ROUTINES} did not arrive")
        place, addresses = cell.home / LANDED_ROUTINES, dict(cell.addresses)
        try:
            rows = [{"name": row["name"], "enabled": row["enabled"], "owner": addresses.get(row["owner"], row["owner"]),
                     "yaml": rewritten_routine(row["yaml"], addresses.get)} for row in json.loads(place.read_bytes())]
        except (ValueError, KeyError, TypeError) as error:
            raise MoveError(f"The routines cannot be used here: {error}") from error
        taken = {row["name"] for row in rows} & {item["name"] for item in self._service.list()["routines"]}
        if taken:
            self.undo(cell)
            raise MoveError(f"This device already has a routine named {', '.join(sorted(taken))}")
        write_private_file_atomic(place, json.dumps(rows).encode())

    def undo(self, cell: MovingCell) -> None:
        if not cell.arriving:
            raise MoveError("Only a landed home can be undone")
        remove_entries(cell.home, [item.name for item in self.owns(cell)])

    def _own(self, cell: MovingCell) -> tuple[str, list[str]]:
        address = self._address_of(cell.agent_id)
        if address is None:
            raise MoveError("The agent is not on this device")
        return address, [item["name"] for item in self._service.list_executed_by(agent=address)["routines"]]

    @staticmethod
    def _expected(files: Iterable[MoveFile]) -> Iterator[MoveFile]:
        for item in files:
            if item.path != LANDED_ROUTINES:
                raise MoveError(f"Not a routine: {item.path}")
            yield item
