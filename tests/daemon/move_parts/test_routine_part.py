"""The routines of an agent arrive as a file with its new address; the new device does not run them yet (#2719)."""

import json
import sqlite3
from contextlib import closing

import pytest
import yaml

from mobe.core.domain.pac.interface import RoutineMovePart
from mobe.core.runtime.ports.interface import Fate, MoveError, MovingCell, Owned, entries, made_entry
from tests.biz.routines.contracts.test_routine import make_service

OLD, NEW, OTHER = "agent:alice:old:worker", "agent:alice:new:worker", "agent:alice:old:other"
FILE = "state/arrived/routines.json"


def routine(name, actor, escalate=OTHER, timeout="user:alice"):
    return yaml.safe_dump({
        "version": 2, "name": name, "mode": "source", "actor": actor, "schedule": {"interval": "15m"},
        "source": {"kind": "taskwarrior", "filter": "+x"},
        "policy": {"routes": [{"tag": "route:a", "escalate_to": escalate}, {"tag": "route:self", "target": "self"}],
                   "task_template": f"{{{{task.description}}}}, ask {OLD}"},
        "on_task_timeout": {"action": "escalate", "escalate_to": timeout}}, sort_keys=False)


@pytest.fixture
def services(tmp_path):
    made = []
    for name in ("old", "new"):
        (tmp_path / name).mkdir()
        made.append(make_service(tmp_path / name, [])[0])
    yield made
    for service in made:
        service.close()


@pytest.fixture
def cells(tmp_path):
    homes = [tmp_path.resolve() / f"{name}-home" for name in ("old", "new")]
    for home in homes:
        home.mkdir(mode=0o700)
    return (MovingCell(homes[0], (), agent_id="a.worker"),
            MovingCell(homes[1], (), moved=((str(homes[0]), str(homes[1])),), addresses=((OLD, NEW),), agent_id="a.worker",
                       arriving=True))


def part(service):
    return RoutineMovePart(service, {"a.worker": OLD}.get)


def test_the_routines_arrive_with_the_new_address_and_are_not_added(services, cells):
    (old, new), (source, target) = services, cells
    old.add(yaml_text=routine("mine", OLD, OLD, OLD), owner=OLD)
    old.add(yaml_text=routine("paused", OLD), owner="user:alice", enabled=False)
    old.add(yaml_text=routine("other", OTHER), owner="user:alice")
    before = old.list()
    part(new).land(target, part(old).export(source))
    rows = {row["name"]: row for row in json.loads((target.home / FILE).read_text())}
    assert {name: (row["owner"], row["enabled"]) for name, row in rows.items()} == {
        "mine": (NEW, True), "paused": ("user:alice", False)}
    mine = yaml.safe_load(rows["mine"]["yaml"])
    assert (mine["actor"], mine["policy"]["routes"][0]["escalate_to"], mine["on_task_timeout"]["escalate_to"]) == (NEW, NEW, NEW)
    assert mine["policy"]["task_template"].endswith(OLD)
    assert yaml.safe_load(rows["paused"]["yaml"])["policy"]["routes"][0]["escalate_to"] == OTHER
    assert new.list() == {"routines": []} and old.list() == before
    assert part(new).owns(target) == (Owned(FILE, Fate.STAYS),)
    part(new).undo(target)
    assert list(entries(target.home)) == []


def test_a_routine_of_another_agent_that_names_this_one_is_reported(services, cells):
    old, source = services[0], cells[0]
    old.add(yaml_text=routine("mine", OLD, OLD), owner=OLD)
    old.add(yaml_text=routine("other", OTHER, OLD), owner="user:alice")
    problem, = part(old).check(source)
    assert not problem.blocks and "other" in problem.message and OLD in problem.message


@pytest.mark.parametrize("statement", [
    "UPDATE routines SET outcomes = '[\"done\"]' WHERE name IN ('mine', 'other')",
    "INSERT INTO routine_schedule_events SELECT name, 1, 'missed', 1, 'offline', 1 FROM routines WHERE name IN ('mine', 'other')",
    "INSERT INTO in_flight SELECT name, 'task', 'run', 'self', 1, 0, 0 FROM routines WHERE name IN ('mine', 'other')",
])
def test_earlier_runs_that_stay_are_named_only_if_there_are_any(services, cells, tmp_path, statement):
    old, source = services[0], cells[0]
    for name, actor in (("mine", OLD), ("unused", OLD), ("other", OTHER)):
        old.add(yaml_text=routine(name, actor), owner=actor)
    assert part(old).check(source) == ()
    with closing(sqlite3.connect(tmp_path / "old/routines.sqlite3")) as connection, connection:
        connection.execute(statement)
    assert [(item.message, item.blocks) for item in part(old).check(source)] == [
        ("Not carried: the history of the routines mine", False)]


def test_a_name_that_is_taken_refuses_the_landing(services, cells):
    (old, new), (source, target) = services, cells
    old.add(yaml_text=routine("mine", OLD), owner=OLD)
    new.add(yaml_text=routine("mine", "agent:alice:new:other"), owner="user:alice")
    with pytest.raises(MoveError, match="mine"):
        part(new).land(target, part(old).export(source))
    assert list(entries(target.home)) == []


def test_only_its_own_file_lands_and_only_on_the_new_device(services, cells):
    (_, new), (source, target) = services, cells
    for wrong in ([], [made_entry("workspace/notes", b"[]")], [made_entry(FILE, b"damaged")], [made_entry(FILE, b'[{"name": "x"}]')]):
        with pytest.raises(MoveError) as refused:
            part(new).land(target, wrong)
        assert "Error(" not in str(refused.value)
        part(new).undo(target)
        assert list(entries(target.home)) == []
    for refused in (lambda: part(new).land(source, []), lambda: part(new).undo(source)):
        with pytest.raises(MoveError):
            refused()


def test_an_agent_that_is_not_here_is_refused(services, cells):
    unknown = RoutineMovePart(services[0], {}.get)
    problem, = unknown.check(cells[0])
    assert problem.blocks
    with pytest.raises(MoveError):
        list(unknown.export(cells[0]))
