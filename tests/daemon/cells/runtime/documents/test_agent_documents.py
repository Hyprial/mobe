"""Where agent cells are kept, and how their owner keeps them right (#1689)."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.domain.cells.documents import CellDocuments
from mobe.core.domain.cells.interface import CELL_PATH_RULES
from mobe.core.domain.cells.codec import decode, encode
from mobe.core.domain.cells.model import Cell, CellBinding
from mobe.core.domain.cells.ports import CellSpec
from mobe.core.domain.cells.runtime.places import named_directories
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError

from tests.daemon.cells.runtime.cell_runtime_support import ORG, runtime, write_as_older_release
from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, Node, clone_node

BOB = "user:bob"
EVE = "user:eve"
AGENT = "a." + "b" * 26
SPEC = CellSpec(kind="agent", binding=CellBinding.subject(AGENT), name="scout")


class Team:
    """bob's node with a cell runtime, beside the space owner's and another member's."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.now = 0.0
        self.owner = Node(OWNER, "owner", path_rules=CELL_PATH_RULES)
        self.space = self.owner.fs.create_space(ORG).space_id
        for member in (BOB, EVE):
            self.owner.fs.invite(self.space, member, "rw")
        self.nodes = [self.owner]
        self.runtimes: list[Any] = []
        self.bob = self.join(BOB, "bob")
        self.eve = self.join(EVE, "eve")
        self.cells, self.log = self.start(self.bob, "bob")

    def close(self) -> None:
        for cells in self.runtimes:
            cells.close()
        for node in self.nodes:
            node.close()

    def join(self, author: str, name: str) -> Node:
        node = clone_node(self.owner, self.space, author, name, path_rules=CELL_PATH_RULES)
        self.nodes.append(node)
        self.cluster = Cluster(self.space, self.nodes)
        return node

    def start(self, node: Node, name: str) -> tuple[Any, Any]:
        cells, log = runtime(
            self.tmp_path, node.fs, name=f"{name}.sqlite3",
            documents=CellDocuments(node.fs, node.author, monotonic=lambda: self.now),
        )
        self.runtimes.append(cells)
        return cells, log

    def settle(self, *runtimes: Any, passes: int = 3) -> None:
        for _ in range(passes):
            for cells in runtimes or (self.cells,):
                cells.run_once()
            self.cluster.settle()
            self.now += 700

    def places(self, node: Node | None = None) -> list[str]:
        """The paths of every live agent document, as *node* sees them."""

        return self.files(node or self.owner, "cells/agent")

    def files(self, node: Node, below: str) -> list[str]:
        rows = node.fs.listdir(self.space, "id:root", recursive=True)
        return sorted(row.path for row in rows if row.kind == "doc" and row.path.startswith(f"{below}/"))

    def directories(self, path: str) -> list[Any]:
        rows = self.owner.fs.listdir(self.space, "id:root", recursive=True)
        return [row for row in rows if row.kind == "dir" and row.path == path]


@pytest.fixture
def team(tmp_path: Path) -> Iterator[Team]:
    made = Team(tmp_path)
    yield made
    made.close()


def current(cell: Cell) -> str:
    return f"cells/agent/bob/{cell.cell_id}.json"


def old(cell: Cell) -> str:
    return f"cells/agent/{cell.cell_id}.json"


def stored(team: Team, node: Node, path: str) -> tuple[Cell, tuple[str, ...]]:
    return decode(node.fs.read_text(team.space, path)[0]), tuple(node.fs.document_authors(team.space, path))


def test_an_agent_cell_is_kept_below_its_owner(team: Team) -> None:
    cell = team.cells.ensure(SPEC)
    team.settle()
    assert team.places() == [current(cell)]
    assert stored(team, team.owner, current(cell)) == (cell, (BOB,))
    assert team.cells.dirty() == frozenset()


def test_an_old_document_moves_to_the_current_place_after_the_upgrade(team: Team) -> None:
    cell = team.cells.ensure(SPEC)
    write_as_older_release(team.bob.fs, team.space, old(cell), encode(cell), BOB)
    row = team.bob.fs.stat(team.space, old(cell))
    team.cells._cache.set_copy(cell.cell_id, team.space, row.node_id, str(row.version))
    team.cells._cache.mark_clean(cell.cell_id, cell.revision)
    team.cells._dirty.clear()
    team.settle()
    assert team.places() == [current(cell)]
    assert stored(team, team.owner, current(cell))[0] == cell
    assert team.cells.dirty() == frozenset()


def test_a_stop_before_the_old_document_is_removed_is_finished(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = team.cells.ensure(SPEC)
    write_as_older_release(team.bob.fs, team.space, old(cell), encode(cell), BOB)

    def stop(*_args: Any, **_options: Any) -> None:
        raise OrgFsError("unavailable", {})

    with monkeypatch.context() as patch:
        patch.setattr(team.bob.fs, "remove", stop)
        team.settle()
    assert team.places() == sorted([old(cell), current(cell)])
    assert "cell.old_document_kept" in team.log.names()
    team.cells.close()
    team.cells, team.log = team.start(team.bob, "bob")
    team.settle()
    assert team.places() == [current(cell)]
    assert stored(team, team.owner, current(cell)) == (cell, (BOB,))


def test_an_older_device_that_keeps_writing_the_old_place_is_answered_at_a_growing_interval(
    team: Team,
) -> None:
    cell = team.cells.ensure(SPEC)
    team.settle()
    written = 0
    for _ in range(60):
        if old(cell) not in team.places(team.bob):
            write_as_older_release(team.bob.fs, team.space, old(cell), encode(cell), BOB)
            written += 1
        team.now += 5
        team.cells.run_once()
        assert current(cell) in team.places(team.bob)
    assert 2 <= written <= 8
    assert team.cells.lookup(cell.cell_id) == cell
    assert team.cells.dirty() == frozenset()


def test_a_change_an_older_device_wrote_is_taken_over(team: Team) -> None:
    cell = team.cells.ensure(SPEC)
    team.settle()
    newer = dataclasses.replace(cell, name="renamed", revision=cell.revision + 3)
    write_as_older_release(team.bob.fs, team.space, old(cell), encode(newer), BOB)
    team.settle()
    assert team.cells.lookup(cell.cell_id) == newer
    assert team.places() == [current(cell)]
    assert stored(team, team.owner, current(cell))[0] == newer


def test_an_older_copy_in_the_old_place_does_not_win(team: Team) -> None:
    cell = team.cells.ensure(SPEC)
    team.settle()
    changed = team.cells.update(cell.cell_id, name="second")
    team.settle()
    write_as_older_release(team.bob.fs, team.space, old(cell), encode(cell), BOB)
    team.settle()
    assert team.cells.lookup(cell.cell_id) == changed
    assert team.places() == [current(cell)]


def test_an_old_document_of_a_cell_this_device_never_held_is_taken_over(team: Team) -> None:
    other, _ = team.start(team.bob, "maker")
    cell = other.ensure(SPEC)
    write_as_older_release(team.bob.fs, team.space, old(cell), encode(cell), BOB)
    team.settle()
    assert team.cells.lookup(cell.cell_id) == cell
    assert team.places() == [current(cell)]


@pytest.mark.parametrize("damage", ["foreign-author", "not-a-cell"])
def test_an_unusable_old_document_stays_and_blocks_nothing(team: Team, damage: str) -> None:
    cell = team.cells.ensure(SPEC)
    text, author = (encode(cell), EVE) if damage == "foreign-author" else ("{}", BOB)
    write_as_older_release(team.bob.fs, team.space, old(cell), text, author)
    team.settle()
    assert team.places() == sorted([old(cell), current(cell)])
    assert team.bob.fs.read_text(team.space, old(cell))[0] == text
    assert team.cells.dirty() == frozenset()
    assert "cell.document_blocked" not in team.log.names()


def test_the_owner_restores_a_document_another_member_wrote(team: Team) -> None:
    cell = team.cells.ensure(SPEC)
    team.settle()
    version = team.eve.fs.stat(team.space, current(cell)).version
    taken = encode(dataclasses.replace(cell, name="taken", revision=9))
    write_as_older_release(team.eve.fs, team.space, current(cell), taken, EVE, expect_version=version)
    team.cluster.settle()
    assert EVE in stored(team, team.bob, current(cell))[1]
    team.settle()
    for node in team.nodes:
        assert stored(team, node, current(cell)) == (cell, (BOB,))
    assert team.cells.lookup(cell.cell_id) == cell


@pytest.mark.parametrize("step", ["emptied", "removed"])
def test_a_repair_that_stopped_halfway_is_finished(
    team: Team, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    cell = team.cells.ensure(SPEC)
    team.settle()
    version = team.eve.fs.stat(team.space, current(cell)).version
    write_as_older_release(team.eve.fs, team.space, current(cell), "{}", EVE, expect_version=version)
    team.cluster.settle()
    stopped = "remove" if step == "emptied" else "write_text"
    real = getattr(team.bob.fs, stopped)

    def fail(space: str, path: str, *args: Any, **options: Any) -> Any:
        if step == "emptied" or args[:1] != ("{}",):
            raise OrgFsError("unavailable", {})
        return real(space, path, *args, **options)

    with monkeypatch.context() as patch:
        patch.setattr(team.bob.fs, stopped, fail)
        team.cells.run_once()
    team.cluster.settle()
    if step == "emptied":
        assert team.bob.fs.read_text(team.space, current(cell))[0] == "{}"
    else:
        assert team.places() == []
    team.cells.close()
    team.cells, team.log = team.start(team.bob, "bob")
    team.settle()
    assert stored(team, team.eve, current(cell)) == (cell, (BOB,))


@pytest.mark.parametrize("removed", ["document", "cells/agent/bob", "cells/agent", "cells"])
def test_the_owner_writes_a_removed_document_again(
    team: Team, monkeypatch: pytest.MonkeyPatch, removed: str
) -> None:
    cell = team.cells.ensure(SPEC)
    team.settle()
    with monkeypatch.context() as patch:
        patch.setattr(team.eve.fs, "_path_rules", None)
        team.eve.fs.remove(team.space, current(cell) if removed == "document" else removed)
    team.cluster.settle()
    assert team.places() == []
    team.settle()
    assert team.places() == [current(cell)]
    assert stored(team, team.owner, current(cell)) == (cell, (BOB,))


def test_a_document_that_keeps_being_removed_returns_at_a_growing_interval(team: Team) -> None:
    cell = team.cells.ensure(SPEC)
    team.settle()
    returned = 0
    for _ in range(60):
        if team.places(team.bob):
            team.bob.fs.remove(team.space, current(cell))
        team.now += 5
        team.cells.run_once()
        returned += bool(team.places(team.bob))
    assert 1 <= returned <= 7


def test_a_removed_retired_cell_is_not_written_again(team: Team) -> None:
    cell = team.cells.ensure(SPEC)
    team.settle()
    team.cells.retire(cell.cell_id)
    team.settle()
    assert stored(team, team.owner, current(cell))[0].retired
    team.bob.fs.remove(team.space, current(cell))
    team.settle()
    assert team.places() == []


def test_another_owners_directory_is_left_alone(team: Team) -> None:
    cell = team.cells.ensure(SPEC)
    write_as_older_release(team.eve.fs, team.space, f"cells/agent/eve/{cell.cell_id}.json", "{}", EVE)
    team.cluster.settle()
    team.settle()
    assert team.places() == [current(cell), f"cells/agent/eve/{cell.cell_id}.json"]
    assert "cell.document_rejected" not in team.log.names()
    assert "cell.document_blocked" not in team.log.names()


DOUBLED = ["cells", "cells/agent", "cells/agent/bob", "document"]


@pytest.mark.parametrize("path", DOUBLED)
def test_two_devices_that_wrote_before_they_synced_end_with_one(team: Team, path: str) -> None:
    if path in DOUBLED[1:]:
        team.owner.fs.mkdir(team.space, "cells")
    if path in DOUBLED[2:]:
        team.owner.fs.mkdir(team.space, "cells/agent")
    team.cluster.settle()
    if path == "document":
        team.bob.fs.mkdir(team.space, "cells/agent/bob")
        team.cluster.settle()
    second = team.join(BOB, "bob-b")
    others, _ = team.start(second, "bob-b")
    space_owner, _ = team.start(team.owner, "owner")
    cell = team.cells.ensure(SPEC)
    others.ensure(SPEC)
    team.cells.run_once()
    others.run_once()
    team.cluster.settle()
    assert len(team.places()) == 2
    team.settle(team.cells, others, space_owner, passes=8)
    assert team.places() == [current(cell)]
    assert len(team.directories("cells/agent/bob")) == 1
    changed = team.cells.update(team.cells.lookup(cell.cell_id).cell_id, name="after")
    team.settle(team.cells, others)
    assert others.lookup(cell.cell_id) == changed
    assert stored(team, team.owner, current(cell)) == (changed, (BOB,))


@pytest.mark.parametrize("path", DOUBLED[:3])
def test_a_directory_another_member_put_there_first_stops_nothing(team: Team, path: str) -> None:
    cell = team.cells.ensure(SPEC)
    write_as_older_release(team.eve.fs, team.space, f"{path}/note.txt", "x", EVE)
    team.cells.run_once()
    team.cluster.settle()
    changed = team.cells.update(cell.cell_id, name="after")
    team.settle()
    assert current(cell) in team.places()
    rows = [row for row in team.owner.fs.listdir(team.space, "id:root", recursive=True)
            if row.path == current(cell)]
    assert len(rows) == 1
    assert decode(team.owner.fs.read_text(team.space, f"id:{rows[0].node_id}")[0]) == changed
    assert team.cells.dirty() == frozenset()


def test_an_idle_pass_reads_no_agent_document(team: Team, monkeypatch: pytest.MonkeyPatch) -> None:
    team.cells.ensure(SPEC)
    team.settle()
    calls: list[str] = []
    for name in ("read_text", "read_text_snapshot", "document_authors", "write_text"):
        real: Callable[..., Any] = getattr(team.bob.fs, name)
        monkeypatch.setattr(team.bob.fs, name, lambda *a, _n=name, _r=real, **k: (calls.append(_n), _r(*a, **k))[1])
    team.cells.run_once()
    assert calls == []


def test_the_runtime_waits_while_the_space_is_unknown(team: Team) -> None:
    documents = CellDocuments(team.bob.fs, BOB)
    assert documents.tend("sp-none", "agent", ["c." + "a" * 26]) == {"c." + "a" * 26: "unknown"}
    assert documents.drop_old(team.space, "c.none", "none", "absent") is False
    with pytest.raises(OrgFsError):
        team.bob.fs.stat(team.space, "cells")


def test_the_directory_of_the_rightful_writer_comes_first() -> None:
    def row(node_id: str, author: str) -> Any:
        return SimpleNamespace(node_id=node_id, name="bob", kind="dir", deleted=False, modified_by=author)

    tree = {"id:first": [row("n3", BOB), row("n1", EVE), row("n2", BOB)], "id:second": [row("n0", BOB)]}
    fs = SimpleNamespace(listdir=lambda _space, parent: tree[parent])
    found = named_directories(fs, "sp", ["id:first", "id:second"], "bob", BOB)
    assert found == ["id:n2", "id:n3", "id:n1", "id:n0"]
