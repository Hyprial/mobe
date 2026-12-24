"""Move the model of every member and the launch rows that name its binding.

A binding belongs to one device, so only the harness, mode and model ID of each
travel, and the new device makes its own. The launch rows travel here too, because
this layer stores them and each names a binding.

Landing leaves the rows in a file of the new home and not in the desired state: a
row there can be started and listed. The step that registers the agent reads the
file. A binding alone makes no agent known.

A row travels stopped, without the program path and the endpoint of the old device.
The conversation and the model of its last start stay in it, so a model that was
changed since then is refused or accepted at the next start as before the move.

The Cell document is not registered yet when the bindings are made, so they are
made against the harness and model that came with them. A start compares them with
the document again.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from mobe.core.runtime.ports.interface import (
    Fate, MoveError, MoveFile, MovingCell, Owned, Problem, made_entry, remove_entries, write_entries,
)
from mobe.kernel import DaemonRequestError, DesiredStateError, HarnessLaunchSpec, write_private_file_atomic

from ..desired_state.bindings.models import LogicalConfiguration
from ..model_binding.coordinator import Coordinator
from ..model_binding.logical import inspect_directory

if TYPE_CHECKING:
    from ..desired_state.store import DesiredStateStore

LANDED_ROWS = "state/arrived/launch.json"
_OPERATION = "agent-move"


@dataclass(frozen=True)
class _ArrivedCell:
    cell_id: str
    intent: dict
    revision: int = 1

    def read(self) -> tuple[_ArrivedCell, dict]:
        return self, self.intent

    def write(self, current: object, intent: dict) -> None:
        raise MoveError("The Cell document of an arriving agent is not changed here")


class ModelMovePart:
    """``list_models`` asks the device the agent moves to."""

    def __init__(self, desired_state: DesiredStateStore, list_models: Callable[[], Iterable[str]]) -> None:
        self._desired, self._list_models = desired_state, list_models

    def check(self, cell: MovingCell) -> tuple[Problem, ...]:
        bindings, operations = self._stored(cell)
        problems = [Problem(f"Member {item.member_id}: a change of its model is not finished")
                    for item in operations if item.phase == "prepared"]
        problems += [Problem(f"Member {item.member_id}: its model connection was saved by an older version; choose the model again")
                     for item in bindings if not isinstance(item.configuration, LogicalConfiguration)]
        known = {item.binding_ref for item in bindings}
        problems += [Problem(f"Member {spec.member} ({spec.harness}): its saved model is missing; choose the model again")
                     for spec in cell.members if spec.model_binding is not None and spec.model_binding["bindingRef"] not in known]
        selections = [(item.agent_id, item.member_id, item.configuration.model) for item in bindings]
        for item, (_, member, model) in zip(inspect_directory(self._list_models, selections)["members"], selections, strict=True):
            if item["reason"] != "available":
                missing = item["reason"] == "model-not-found"
                problems.append(Problem(f"Member {member}: the new device does not have the model {model}" if missing else
                                        f"Member {member}: the model {model} cannot be checked on the new device", blocks=False))
        return tuple(problems)

    def owns(self, cell: MovingCell) -> tuple[Owned, ...]:
        return (Owned(LANDED_ROWS, Fate.STAYS),) if (cell.home / LANDED_ROWS).is_file() else ()

    def export(self, cell: MovingCell) -> Iterator[MoveFile]:
        bindings, _ = self._stored(cell)
        member = {item.binding_ref: item.member_id for item in bindings}
        yield made_entry(LANDED_ROWS, json.dumps({
            "models": [{"member": item.member_id, "harness": item.configuration.harness, "mode": item.configuration.mode,
                        "model": item.configuration.model} for item in bindings],
            "rows": [{"binding": None if spec.model_binding is None else member[spec.model_binding["bindingRef"]],
                      "row": replace(spec, command=(), endpoint=None, model_binding=None, status="stopped").to_json()}
                     for spec in cell.members],
        }).encode())

    def land(self, cell: MovingCell, files: Iterable[MoveFile]) -> None:
        if not cell.arriving:
            raise MoveError("Launch rows land only on the device the agent moves to")
        if any(self._stored(cell)):
            raise MoveError("This device already has a model choice for the arriving agent")
        if not write_entries(cell.home, self._expected(files)):
            raise MoveError(f"{LANDED_ROWS} did not arrive")
        place, addresses = cell.home / LANDED_ROWS, dict(cell.addresses)
        try:
            body = json.loads(place.read_bytes())
            made = {item["member"]: self._bind(cell, addresses.get(item["member"], item["member"]), item) for item in body["models"]}
            rows = [{"row": self._corrected(cell, addresses, item, made).to_json()} for item in body["rows"]]
        except (ValueError, KeyError, TypeError, DesiredStateError, DaemonRequestError) as error:
            raise MoveError(f"The members cannot be set up here: {error!r}") from error
        write_private_file_atomic(place, json.dumps({"rows": rows}).encode())

    def undo(self, cell: MovingCell) -> None:
        if not cell.arriving:
            raise MoveError("Only a landed home can be undone")
        _, operations = self._stored(cell)
        if operations and all(item.operation_id == _OPERATION for item in operations):
            self._desired.model_binding_store.clear_agent_bindings(cell.agent_id)
        remove_entries(cell.home, [item.name for item in self.owns(cell)])

    def _stored(self, cell: MovingCell) -> tuple[list, list]:
        if not cell.agent_id or not cell.cell_id:
            raise MoveError("The moving agent has no identity")
        state = self._desired.load()
        return ([item for item in state.model_bindings if item.agent_id == cell.agent_id],
                [item for item in state.model_binding_operations if item.agent_id == cell.agent_id])

    @staticmethod
    def _expected(files: Iterable[MoveFile]) -> Iterator[MoveFile]:
        for item in files:
            if item.path != LANDED_ROWS:
                raise MoveError(f"Not a launch row: {item.path}")
            yield item

    def _bind(self, cell: MovingCell, member: str, item: dict) -> dict:
        intent = {"kind": item["harness"], "model": item["model"]}
        coordinator = Coordinator(
            self, cell.agent_id, member, store=self._desired.model_binding_store, cell=_ArrivedCell(cell.cell_id, intent),
            authorize=None, configuration_type=LogicalConfiguration)
        return coordinator.adopt_committed_selection(
            cell.agent_id, member, item["model"], harness=item["harness"], mode=item["mode"], operation_id=_OPERATION,
            expected_binding=0, expected_cell=1)

    @staticmethod
    def _corrected(cell: MovingCell, addresses: dict[str, str], item: dict, made: dict[str, dict]) -> HarnessLaunchSpec:
        def new(value: str) -> str:
            flag, equals, path = value.partition("=") if value.startswith("-") else ("", "", value)
            return f"{flag}{equals}{cell.new_path(path) or path}"

        spec = HarnessLaunchSpec.from_json(item["row"], "arrived row")
        return replace(
            spec, member=addresses.get(spec.member, spec.member), args=tuple(new(value) for value in spec.args),
            cwd=None if spec.cwd is None else new(spec.cwd),
            model_binding=None if item["binding"] is None else made[item["binding"]])
