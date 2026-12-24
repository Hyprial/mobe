"""The agents of an organization come from verified agent cells (#1686)."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from mobe.core.domain.cells.codec import encode
from mobe.core.domain.cells.model import Cell, CellBinding, CellMember, CellScope
from mobe.core.domain.cells.org_agents import OrgAgentView
from mobe.core.domain.cells.runtime.layout import cell_path
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.kernel import mint_cell_id, subject_cell_id

from tests.daemon.cells.org_agents.test_space_bindings import BOB, EVE, Space
from tests.daemon.cells.runtime.cell_runtime_support import authority_for
from tests.daemon.orgfs.coordinator.support import OWNER


class Counting:
    """The file system of one node, counting document reads."""

    def __init__(self, fs: Any) -> None:
        self._fs = fs
        self.reads = 0
        self.fail: str | None = None

    def __getattr__(self, name: str) -> Any:
        if name == self.fail:
            raise OrgFsError("unavailable", {"message": "test"})
        if name == "read_text_snapshot":
            self.reads += 1
        return getattr(self._fs, name)


class View:
    def __init__(self, space: Space) -> None:
        self.space = space
        self.fs = Counting(space.bob.fs)
        self.view = OrgAgentView(self.fs, space.bindings)

    def scan(self) -> Any:
        self.view.refresh((self.space.ref,))
        return self.view.agents(self.space.id)

    def listed(self) -> list[tuple[str, str]]:
        return [(row.agent_id, row.writer) for row in self.scan().cells if not row.cell.retired]

    def put(self, cell: Cell | str, author: str = OWNER, *, path: str | None = None) -> None:
        if path is None:
            assert isinstance(cell, Cell)
            path = cell_path("agent", cell.cell_id, author)
        self.space.store(cell, author=author, path=path)


def mint_agent_id() -> str:
    return f"a.{mint_cell_id().removeprefix('c.')}"


def agent(agent_id: str, owner: str = OWNER, **changes: Any) -> Cell:
    return dataclasses.replace(Cell(
        cell_id=subject_cell_id("agent", agent_id), kind="agent", authority=authority_for(owner),
        scope=CellScope.of_org(), binding=CellBinding.subject(agent_id), name="helper",
        members=(CellMember(f"agent:{owner.removeprefix('user:')}:mac:{agent_id}", "harness"),),
        revision=1, updated_at_ms=1,
    ), **changes)


@pytest.fixture
def view(tmp_path: Path) -> Iterator[View]:
    space = Space(tmp_path / "cells.sqlite3")
    space.store(space.cell(OWNER, BOB, EVE))
    yield View(space)
    space.close()


def test_nothing_is_known_before_the_first_scan(view: View) -> None:
    assert view.view.agents(view.space.id) is None


def test_another_members_agent_is_seen_in_both_layouts(view: View) -> None:
    new, old = mint_agent_id(), mint_agent_id()
    view.put(agent(new))
    view.put(agent(old), path=cell_path("agent", agent(old).cell_id))
    assert sorted(view.listed()) == sorted([(new, OWNER), (old, OWNER)])
    found = view.scan()
    assert (found.unverified, found.missing, found.ambiguous) == (0, 0, frozenset())
    assert not any(row.atomic_json for row in found.cells)


@pytest.mark.parametrize("change", ["author", "directory", "other-name", "not-a-cell", "no-agent-id"])
def test_a_document_that_does_not_fit_lists_nobody(view: View, change: str) -> None:
    good = agent(mint_agent_id())
    path = cell_path("agent", good.cell_id, OWNER)
    if change == "author":
        view.put(good, BOB, path=path)
    elif change == "directory":
        view.put(good, path=cell_path("agent", good.cell_id, BOB))
    elif change == "other-name":
        view.put(good, path=cell_path("agent", agent(mint_agent_id()).cell_id, OWNER))
    elif change == "not-a-cell":
        view.put("[]", path=path)
    else:
        view.put(agent("not-an-id"))
    found = view.scan()
    assert (found.cells, found.unverified) == ((), 1)


def test_the_current_layout_replaces_the_older_one(view: View) -> None:
    agent_id = mint_agent_id()
    view.put(agent(agent_id, name="old", revision=9), path=cell_path("agent", agent(agent_id).cell_id))
    view.put(agent(agent_id, name="new"))
    assert [row.cell.name for row in view.scan().cells] == ["new"]


def test_a_withdrawn_document_is_neither_listed_nor_a_problem(view: View) -> None:
    cell = agent(mint_agent_id())
    view.put(cell)
    assert len(view.scan().cells) == 1
    view.put("{}", path=cell_path("agent", cell.cell_id, OWNER))
    found = view.scan()
    assert (found.cells, found.unverified) == ((), 0)


def test_a_document_blanked_by_somebody_else_is_a_problem(view: View) -> None:
    cell = agent(mint_agent_id())
    view.put(cell)
    view.put("{}", BOB, path=cell_path("agent", cell.cell_id, OWNER))
    found = view.scan()
    assert (found.cells, found.unverified) == ((), 1)


def test_two_owners_of_one_agent_id_are_both_marked(view: View) -> None:
    agent_id = mint_agent_id()
    view.put(agent(agent_id))
    view.put(agent(agent_id, BOB), BOB)
    assert view.scan().ambiguous == {agent_id}


def test_somebody_elses_retirement_does_not_count(view: View) -> None:
    agent_id = mint_agent_id()
    view.put(agent(agent_id))
    view.put(agent(agent_id, BOB, retired=True), BOB)
    assert view.listed() == [(agent_id, OWNER)]
    assert view.scan().ambiguous == frozenset()


@pytest.mark.parametrize("count", [10, 60, 1000])
def test_unchanged_documents_are_not_read_again(view: View, count: int, monkeypatch) -> None:
    cells = [agent(mint_agent_id()) for _ in range(count)]
    with monkeypatch.context() as bulk:
        bulk.setattr(view.space.cluster, "settle", lambda: None)
        for cell in cells:
            view.put(cell)
    view.space.cluster.settle()
    assert len(view.scan().cells) == count
    view.fs.reads = 0
    view.scan()
    assert view.fs.reads == 0
    view.put(dataclasses.replace(cells[0], name="renamed", revision=2))
    assert "renamed" in {row.cell.name for row in view.scan().cells}
    assert view.fs.reads == 1


def test_a_changed_binding_is_applied_without_reading_agents_again(view: View) -> None:
    cell = agent(mint_agent_id(), BOB)
    view.space.store(view.space.cell(OWNER, EVE))
    view.put(cell, BOB)
    found = view.scan()
    assert (found.cells, found.unverified) == ((), 1)
    view.space.store(dataclasses.replace(view.space.cell(OWNER, BOB, EVE), revision=2))
    view.fs.reads = 0
    assert view.listed() == [(cell.binding.value, BOB)]
    assert view.fs.reads == 0


def test_a_space_that_cannot_be_read_lists_nobody_until_it_can(view: View) -> None:
    view.put(agent(mint_agent_id()))
    assert len(view.scan().cells) == 1
    view.fs.fail = "listdir"
    view.space.bindings = view.space.fresh()
    found = view.scan()
    assert found.failed and found.cells == ()
    view.fs.fail = None
    assert len(view.scan().cells) == 1


def test_a_document_whose_content_is_missing_is_counted_and_read_later(view: View) -> None:
    view.put(agent(mint_agent_id()))
    view.fs.fail = "document_authors"
    view.space.resolve()
    found = view.scan()
    assert (found.cells, found.missing) == ((), 1)
    view.fs.fail = None
    assert len(view.scan().cells) == 1


def test_a_space_this_device_left_is_forgotten(view: View) -> None:
    view.put(agent(mint_agent_id()))
    view.scan()
    view.view.refresh(())
    assert view.view.agents(view.space.id) is None


@pytest.mark.parametrize("atomic", [False, True])
def test_the_storage_format_is_part_of_a_snapshot(view: View, atomic: bool) -> None:
    fs, space_id = view.space.owner.fs, view.space.id
    content = encode(agent(mint_agent_id()))
    options = {"atomic_json": True} if atomic else {}
    node = fs.write_text(space_id, "note.json", content, create_only=True, **options)
    for include in (True, False, False):
        snapshot = fs.read_text_snapshot(space_id, f"id:{node.node_id}", include_recorded_authors=include)
        assert (snapshot.content, snapshot.atomic_json) == (content, atomic)


def test_a_directory_no_user_can_own_does_not_stop_the_scan(view: View, monkeypatch) -> None:
    agent_id = mint_agent_id()
    view.put(agent(agent_id))
    before = view.scan()
    listdir = view.fs.listdir

    def with_odd_directory(space_id: str, path: str) -> Any:
        rows = tuple(listdir(space_id, path))
        extra = tuple(dataclasses.replace(row, name="a:b") for row in rows if row.kind == "dir")
        return (*rows, *extra)

    monkeypatch.setattr(view.fs, "listdir", with_odd_directory, raising=False)
    after = view.scan()
    assert not after.failed
    assert view.listed() == [(agent_id, OWNER)]
    assert after.incomplete_writers == before.incomplete_writers
