# Decision record (file header; no inline comments by repository rule):
# - Every case makes two moves through one ``AppSourceHost``, which is what
#   remembers the programs of the first.  Nothing is handed to the proof.
# - Each refusal has a twin, or a second half, in which the move goes through.
"""What a second move does with the programs the first one remembered."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ...source.fakes import TARGET_NODE
from ..support import Program, World, held_by_connector, running_member
from ..test_source_refusal import _refused, _service

NO_GROUP = "does not have a process group of its own"


@pytest.mark.parametrize("held", [True, False])
def test_a_program_outside_its_group_is_refused_the_second_time_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    app, world = running_member(tmp_path, monkeypatch, held=held, leads_group=False)
    service, _link = _service(app, monkeypatch)
    first = _refused(service)
    assert NO_GROUP in first.message
    second = _refused(service)
    assert (second.code, second.message) == (first.code, first.message)
    assert app.kinds == [] and world.programs[101].killed is False
    world.programs[101].leads_group = True
    assert service.run("w1", to=TARGET_NODE)["ok"] is True


def test_an_unreadable_birth_does_not_hide_the_group_the_second_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch, held=False, leads_group=False)
    service, _link = _service(app, monkeypatch)
    assert NO_GROUP in _refused(service).message
    world.programs[101].birth_readable = False
    assert NO_GROUP in _refused(service).message
    assert app.kinds == [] and world.programs[101].killed is False
    world.programs[101].leads_group = True
    assert service.run("w1", to=TARGET_NODE)["ok"] is True


def _restart_as(app: Any, world: World, pid: int) -> None:
    for process in tuple(app._member_terminal_connector._processes):
        process.stop()
    world.end(101)
    world.core = "core-2"
    held_by_connector(app, world, world.run("tui", "t2", pid))


@pytest.mark.parametrize(
    ("successor", "proven"),
    [
        (Program("birth-other", other_user=True), True),
        (Program("birth-other", other_user=True, birth_readable=False), False),
        (Program("birth-101", other_user=True), False),
    ],
)
def test_a_remembered_pid_that_belongs_to_another_user_now(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, successor: Program, proven: bool
) -> None:
    app, world = running_member(tmp_path, monkeypatch)
    service, _link = _service(app, monkeypatch)
    assert service.run("w1", to=TARGET_NODE, dry_run=True)["ok"] is True
    assert service._host._left == {app.record.uri: {(101, "birth-101"): True}}
    _restart_as(app, world, 105)
    world.programs[101] = successor
    if proven:
        assert service.run("w1", to=TARGET_NODE)["ok"] is True
        return
    assert "101" in _refused(service).message
    assert app.kinds == [] and world.programs[105].killed is False
