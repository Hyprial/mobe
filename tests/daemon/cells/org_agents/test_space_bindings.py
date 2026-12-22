"""Which user name writes for which uid comes from the owner's org cell (#1686)."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from mobe.core.domain.cells.codec import encode
from mobe.core.domain.cells.model import Cell, CellBinding, CellMember, CellScope
from mobe.core.domain.cells.org_agents import OrgBindings
from mobe.core.domain.cells.ports import SpaceRef
from mobe.core.domain.cells.runtime import CellCache
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.kernel import keyed_cell_id

from tests.daemon.cells.runtime.cell_runtime_support import (
    ORG,
    authority_for,
    identity_for,
    uid_for,
    write_as_older_release,
)
from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, Node, clone_node

BOB = "user:bob"
EVE = "user:eve"
ISSUER = "https://id.example"


class Space:
    """The owner's node and bob's, with bob resolving the bindings."""

    def __init__(self, database: Path) -> None:
        self.owner = Node(OWNER, "owner")
        self.id = self.owner.fs.create_space(ORG).space_id
        for member in (BOB, EVE):
            self.owner.fs.invite(self.id, member, "rw")
        self.bob = clone_node(self.owner, self.id, BOB, "bob")
        self.cluster = Cluster(self.id, [self.owner, self.bob])
        self.database = database
        self.cache = CellCache(database)
        self.bindings = self.fresh()

    @property
    def ref(self) -> SpaceRef:
        return SpaceRef(self.id, OWNER, "org", ORG)

    def fresh(self) -> OrgBindings:
        return OrgBindings(self.bob.fs, identity_for(BOB, ISSUER), self.cache)

    def close(self) -> None:
        self.cache.close()
        for node in (self.owner, self.bob):
            node.close()

    def restart(self) -> None:
        self.cache.close()
        self.cache = CellCache(self.database)
        self.bindings = self.fresh()

    def cell(self, *people: str, authority: str = OWNER, names: dict[str, str] | None = None, **params: Any) -> Cell:
        owner = f"u.{uid_for(authority)}"
        ids = {who: f"u.{uid_for(who)}" for who in people}
        return Cell(
            cell_id=keyed_cell_id("org", authority_for(authority), self.id), kind="org",
            authority=authority_for(authority), scope=CellScope.of_org(ORG),
            binding=CellBinding.keyed(self.id), name=ORG,
            members=tuple(CellMember(uid, "owner" if uid == owner else "member") for uid in ids.values()),
            params={
                "org.name": ORG, "org.issuer": ISSUER, "org.directorySpace": self.id,
                "org.tailnet": self.id, "org.parent": None,
                "org.members": {
                    uid: {"username": (names or {}).get(who, who).removeprefix("user:"), "joinedAtMs": 1,
                          "invitedBy": owner, "devices": []}
                    for who, uid in ids.items()
                },
                **params,
            },
            revision=1, updated_at_ms=1,
        )

    def store(self, cell: Cell | str, *, author: str = OWNER, path: str | None = None) -> None:
        node = self.owner if author == OWNER else self.bob
        path = path or f"cells/org/{cell.cell_id}.json"
        try:
            options = {"expect_version": node.fs.stat(self.id, path).version}
        except OrgFsError:
            options = {"create_only": True}
        text = cell if isinstance(cell, str) else encode(cell)
        write_as_older_release(node.fs, self.id, path, text, author, **options)
        self.cluster.settle()

    def resolve(self) -> Any:
        return self.bindings.resolve(self.ref)


@pytest.fixture
def space(tmp_path: Path) -> Iterator[Space]:
    made = Space(tmp_path / "cells.sqlite3")
    yield made
    made.close()


def test_the_owners_org_cell_names_each_writer(space: Space) -> None:
    space.store(space.cell(OWNER, BOB, EVE))
    found = space.resolve()
    assert found.state == "verified"
    assert dict(found.writers) == {authority_for(who): who for who in (OWNER, BOB, EVE)}
    assert found.writer_of(authority_for("user:mallory")) is None


def test_a_member_the_owner_has_not_recorded_yet_has_no_writer(space: Space) -> None:
    space.store(space.cell(OWNER, EVE))
    found = space.resolve()
    assert found.state == "verified" and found.writer_of(authority_for(BOB)) is None


def test_without_an_org_cell_there_is_no_binding(space: Space) -> None:
    found = space.resolve()
    assert (found.state, found.reason, dict(found.writers)) == ("none", "org-cell-missing", {})


@pytest.mark.parametrize(("change", "reason"), [
    ("author", "org-cell-author"),
    ("issuer", "org-cell-issuer"),
    ("owner-name", "org-cell-owner"),
    ("other-authority", "org-cell-owner"),
    ("my-name-taken", "org-cell-local-identity"),
    ("my-uid-renamed", "org-cell-local-identity"),
    ("not-a-cell", "org-cell-invalid"),
    ("retired", "org-cell-retired"),
])
def test_an_org_cell_that_does_not_fit_binds_nothing(space: Space, change: str, reason: str) -> None:
    good = space.cell(OWNER, BOB, EVE)
    if change == "author":
        space.store(good, author=BOB)
    elif change == "not-a-cell":
        space.store("{}", path=f"cells/org/{good.cell_id}.json")
    else:
        space.store({
            "issuer": lambda: space.cell(OWNER, BOB, **{"org.issuer": "https://other.example"}),
            "owner-name": lambda: space.cell(OWNER, BOB, names={OWNER: "user:someone"}),
            "other-authority": lambda: space.cell(EVE, BOB, authority=EVE),
            "my-name-taken": lambda: space.cell(OWNER, EVE, names={EVE: BOB}),
            "my-uid-renamed": lambda: space.cell(OWNER, BOB, names={BOB: "user:robert"}),
            "retired": lambda: dataclasses.replace(good, retired=True),
        }[change]())
    found = space.resolve()
    assert (found.state, found.reason, dict(found.writers)) == ("none", reason, {})


@pytest.mark.parametrize("damage", ["missing", "emptied", "foreign"])
def test_the_last_verified_bindings_are_used_while_the_org_cell_is_damaged(space: Space, damage: str) -> None:
    cell = space.cell(OWNER, BOB, EVE)
    path = f"cells/org/{cell.cell_id}.json"
    space.store(cell)
    before = dict(space.resolve().writers)
    if damage == "missing":
        space.owner.fs.remove(space.id, path)
        space.cluster.settle()
    elif damage == "emptied":
        space.store("{}", path=path)
    else:
        space.store(dataclasses.replace(cell, name="changed"), author=BOB)
    for _ in range(2):
        found = space.resolve()
        assert (found.state, dict(found.writers)) == ("carried", before)
        space.restart()
    space.bindings.keep_only(())
    space.restart()
    assert space.resolve().state == "none"


def test_a_newer_org_cell_replaces_the_bindings(space: Space) -> None:
    space.store(space.cell(OWNER, BOB, EVE))
    space.resolve()
    space.store(dataclasses.replace(space.cell(OWNER, BOB), revision=2))
    found = space.resolve()
    assert found.state == "verified" and found.writer_of(authority_for(EVE)) is None


def test_two_org_cells_of_one_authority_give_one_binding(space: Space) -> None:
    older, newer = space.cell(OWNER, BOB), dataclasses.replace(space.cell(OWNER, BOB, EVE), revision=2)
    path = f"cells/org/{older.cell_id}.json"
    space.owner.fs.mkdir(space.id, "cells")
    space.owner.fs.mkdir(space.id, "cells/org")
    space.cluster.settle()
    second = clone_node(space.owner, space.id, OWNER, "owner-b")
    space.owner.fs.write_text(space.id, path, encode(older), create_only=True)
    second.fs.write_text(space.id, path, encode(newer), create_only=True)
    Cluster(space.id, [space.owner, space.bob, second]).settle()
    found = space.resolve()
    assert found.state == "verified" and found.writer_of(authority_for(EVE)) == EVE


def test_org_cells_of_two_authorities_give_no_binding(space: Space) -> None:
    space.store(space.cell(OWNER, BOB))
    space.resolve()
    space.store(space.cell("user:owner-2", BOB, authority="user:owner-2", names={"user:owner-2": OWNER}))
    found = space.resolve()
    assert (found.state, found.reason, dict(found.writers)) == ("none", "several-authorities", {})


def test_an_unchanged_org_cell_is_read_once(space: Space, monkeypatch: pytest.MonkeyPatch) -> None:
    space.store(space.cell(OWNER, BOB))
    first = space.resolve()
    monkeypatch.setattr(space.bob.fs, "read_text_snapshot", None)
    assert space.resolve() == first


def test_an_unreadable_org_cell_is_read_again(space: Space, monkeypatch: pytest.MonkeyPatch) -> None:
    space.store(space.cell(OWNER, BOB))

    def fail(*_args: Any, **_options: Any) -> None:
        raise OrgFsError("unavailable", {})

    with monkeypatch.context() as patch:
        patch.setattr(space.bob.fs, "read_text_snapshot", fail)
        assert space.resolve().reason == "org-cell-unreadable"
    assert space.resolve().state == "verified"
