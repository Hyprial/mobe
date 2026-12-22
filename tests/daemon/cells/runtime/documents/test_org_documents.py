"""The org cell document belongs to the space owner (#1747).

Other members' local writes, removals and moves are refused.  The owner's
runtime puts back a document that is missing or that another member wrote,
and adopts a remote retirement only when ``directory/org.json`` records that
the org was deleted.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.composition.cells.documents import sole_authority
from mobe.core.domain.cells.documents import CellDocuments
from mobe.core.domain.cells.interface import CELL_PATH_RULES
from mobe.core.domain.cells.codec import decode, encode
from mobe.core.domain.cells.model import Cell, CellBinding, CellMember, CellScope
from mobe.core.domain.cells.ports import CellSpec
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.runtime.ports import TailnetError
from mobe.kernel import mint_cell_id

from tests.daemon.cells.runtime.cell_runtime_support import ORG, runtime, uid_for
from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, Node, clone_node

MEMBER = "user:mallory"
META = "directory/org.json"


class Org:
    """An owner node with a cell runtime, plus one other member's node."""

    def __init__(self, tmp_path: Path, *, second_device: bool = False) -> None:
        self.owner = Node(OWNER, "owner-a", path_rules=CELL_PATH_RULES)
        self.space = self.owner.fs.create_space(f"{ORG}").space_id
        self.owner.fs.invite(self.space, MEMBER, "rw")
        self.owner.fs.mkdir(self.space, "directory")
        self.set_state("active")
        self.now = 0.0
        self.sole: dict[str, bool | None] = {}
        self.cells, self.log = self.start(self.owner, tmp_path / "a.sqlite3")
        self.cell = self.cells.ensure(self.spec())
        self.cells.run_once()
        self.path = f"cells/org/{self.cell.cell_id}.json"
        self.member = clone_node(self.owner, self.space, MEMBER, "member", path_rules=CELL_PATH_RULES)
        nodes = [self.owner, self.member]
        self.second: Node | None = None
        if second_device:
            self.second = clone_node(self.owner, self.space, OWNER, "owner-b", path_rules=CELL_PATH_RULES)
            self.other_cells, self.other_log = self.start(self.second, tmp_path / "b.sqlite3")
            self.other_cells.run_once()
            nodes.append(self.second)
        self.cluster = Cluster(self.space, nodes)
        self.cluster.settle()

    def close(self) -> None:
        self.cells.close()
        if self.second is not None:
            self.other_cells.close()
        for node in self.cluster.nodes.values():
            node.close()

    def start(self, node: Node, database: Path) -> tuple[Any, Any]:
        return runtime(
            database.parent, node.fs, name=database.name,
            documents=CellDocuments(
                node.fs, OWNER, lambda tailnet: self.sole.get(node.node_id, False) if tailnet == self.space else None,
                monotonic=lambda: self.now,
            ),
        )

    def spec(self) -> CellSpec:
        owner = f"u.{uid_for(OWNER)}"
        return CellSpec(
            kind="org", binding=CellBinding.keyed(self.space), scope=CellScope.of_org(ORG), name=ORG,
            members=(CellMember(owner, "owner"),), params=self.params(OWNER),
        )

    def params(self, *people: str) -> dict[str, Any]:
        owner = f"u.{uid_for(OWNER)}"
        return {
            "org.name": ORG, "org.issuer": "https://id.example", "org.directorySpace": self.space,
            "org.tailnet": self.space, "org.parent": None,
            "org.members": {
                f"u.{uid_for(who)}": {"username": who.removeprefix("user:"), "joinedAtMs": 1,
                                      "invitedBy": owner, "devices": []}
                for who in people
            },
        }

    def set_state(self, state: str) -> None:
        text = json.dumps({"state": state})
        try:
            version = self.owner.fs.stat(self.space, META).version
        except OrgFsError:
            self.owner.fs.write_text(self.space, META, text, create_only=True)
        else:
            self.owner.fs.write_text(self.space, META, text, expect_version=version)

    def add_member(self, cells: Any) -> Cell:
        return cells.update(
            self.cell.cell_id, params=self.params(OWNER, MEMBER),
            members=(CellMember(f"u.{uid_for(OWNER)}", "owner"), CellMember(f"u.{uid_for(MEMBER)}", "member")),
        )

    def document(self, node: Node) -> tuple[Cell, tuple[str, ...]]:
        return decode(node.fs.read_text(self.space, self.path)[0]), tuple(
            node.fs.document_authors(self.space, self.path)
        )

    def without_rule(self, monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
        """Run *change* as a release that has no rules for ``cells/``."""

        with monkeypatch.context() as patch:
            for node in self.cluster.nodes.values():
                patch.setattr(node.fs, "_path_rules", None)
            change()
        self.cluster.settle()

    def damage(self, monkeypatch: pytest.MonkeyPatch, node: Node | None = None) -> None:
        fs = (node or self.member).fs
        cell = dataclasses.replace(self.document(node or self.member)[0], name="changed")
        self.without_rule(monkeypatch, lambda: fs.write_text(
            self.space, self.path, encode(cell), expect_version=fs.stat(self.space, self.path).version))

    def store_retired(self, node: Node) -> Cell:
        cell, _ = self.document(node)
        retired = dataclasses.replace(cell, retired=True, revision=cell.revision + 5,
                                      updated_at_ms=cell.updated_at_ms + 1)
        node.fs.write_text(self.space, self.path, encode(retired),
                           expect_version=node.fs.stat(self.space, self.path).version)
        self.cluster.settle()
        return retired


@pytest.fixture
def make_org(tmp_path: Path) -> Iterator[Callable[..., Org]]:
    made: list[Org] = []

    def make(**options: Any) -> Org:
        made.append(Org(tmp_path, **options))
        return made[-1]

    yield make
    for org in made:
        org.close()


@pytest.mark.parametrize("change", ["write", "create", "remove", "purge", "remove-parent", "rename",
                                    "move-parent", "move-root", "move-in"])
def test_another_member_cannot_change_the_directory(make_org: Callable[..., Org], change: str) -> None:
    org = make_org()
    fs, space, path = org.member.fs, org.space, org.path
    fs.write_text(space, "note.json", "{}", create_only=True)
    changes = {
        "write": lambda: fs.write_text(space, path, "{}", expect_version=fs.stat(space, path).version),
        "create": lambda: fs.write_text(space, "cells/org/extra.json", "{}", create_only=True),
        "remove": lambda: fs.remove(space, path),
        "purge": lambda: fs.remove(space, path, permanent=True),
        "remove-parent": lambda: fs.remove(space, "cells"),
        "rename": lambda: fs.move(space, path, "cells/org/other.json"),
        "move-parent": lambda: fs.move(space, "cells/org", "cells/elsewhere"),
        "move-root": lambda: fs.move(space, "cells", "elsewhere"),
        "move-in": lambda: fs.move(space, "note.json", "cells/org/note.json"),
    }
    with pytest.raises(OrgFsError) as refused:
        changes[change]()
    assert refused.value.code == "protected-path"
    org.cluster.settle()
    for node in (org.owner, org.member):
        cell, authors = org.document(node)
        assert cell == org.cell and authors == (OWNER,)
        assert [row.name for row in node.fs.listdir(space, "cells/org")] == [path.rsplit("/", 1)[1]]


def test_other_cell_directories_stay_open_to_members(make_org: Callable[..., Org]) -> None:
    org = make_org()
    agent = mint_cell_id()
    org.member.fs.mkdir(org.space, "cells/agent")
    org.member.fs.write_text(org.space, f"cells/agent/{agent}.json", "{}", create_only=True)
    org.member.fs.remove(org.space, f"cells/agent/{agent}.json")
    org.cells.run_once()
    assert org.add_member(org.cells).revision == 2


def test_the_owner_restores_a_document_another_member_wrote(
    make_org: Callable[..., Org], monkeypatch: pytest.MonkeyPatch
) -> None:
    org = make_org()
    org.damage(monkeypatch)
    assert MEMBER in org.document(org.owner)[1]
    org.cells.run_once()
    org.cluster.settle()
    for node in (org.owner, org.member):
        cell, authors = org.document(node)
        assert cell == org.cell and authors == (OWNER,)
    changed = org.add_member(org.cells)
    org.cells.run_once()
    org.cluster.settle()
    assert org.document(org.member)[0] == changed
    assert org.cells.dirty() == frozenset()


@pytest.mark.parametrize("removed", ["document", "cells/org", "cells"])
def test_the_owner_restores_a_missing_document(
    make_org: Callable[..., Org], monkeypatch: pytest.MonkeyPatch, removed: str
) -> None:
    org = make_org()
    target = org.path if removed == "document" else removed
    org.without_rule(monkeypatch, lambda: org.member.fs.remove(org.space, target))
    with pytest.raises(OrgFsError):
        org.document(org.owner)
    org.cells.run_once()
    org.cluster.settle()
    assert org.document(org.member) == (org.cell, (OWNER,))


def test_an_undecodable_document_the_owner_wrote_is_left_alone(make_org: Callable[..., Org]) -> None:
    org = make_org()
    text = org.owner.fs.read_text(org.space, org.path)[0].replace("mobe-cell/v1", "mobe-cell/v9")
    org.owner.fs.write_text(org.space, org.path, text,
                            expect_version=org.owner.fs.stat(org.space, org.path).version)
    org.cells.run_once()
    org.cells.run_once()
    assert org.owner.fs.read_text(org.space, org.path)[0] == text


def test_a_device_leaves_documents_of_a_space_it_does_not_own(make_org: Callable[..., Org]) -> None:
    org = make_org()
    documents = CellDocuments(org.member.fs, MEMBER)
    assert documents.tend(org.space, "org", ["c." + "a" * 26]) == {"c." + "a" * 26: "unknown"}
    assert documents.tend(org.space, "org", [org.cell.cell_id]) == {org.cell.cell_id: "unknown"}
    assert org.document(org.member) == (org.cell, (OWNER,))


def test_repeated_damage_is_repaired_at_a_growing_interval(
    make_org: Callable[..., Org], monkeypatch: pytest.MonkeyPatch
) -> None:
    org = make_org()
    org.damage(monkeypatch)
    org.cells.run_once()
    org.cluster.settle()
    org.damage(monkeypatch)
    org.cells.run_once()
    assert MEMBER in org.document(org.owner)[1]
    org.now += 6
    org.cells.run_once()
    assert org.document(org.owner)[1] == (OWNER,)


def test_two_owner_devices_repairing_at_once_converge(
    make_org: Callable[..., Org], monkeypatch: pytest.MonkeyPatch
) -> None:
    org = make_org(second_device=True)
    assert org.second is not None
    org.damage(monkeypatch)
    org.cells.run_once()
    org.other_cells.run_once()
    org.cluster.settle()
    for _ in range(3):
        org.now += 60
        org.cells.run_once()
        org.other_cells.run_once()
        org.cluster.settle()
    for node in (org.owner, org.second, org.member):
        assert len(node.fs.listdir(org.space, "cells/org")) == 1
        assert org.document(node) == (org.cell, (OWNER,))
    changed = org.add_member(org.other_cells)
    org.other_cells.run_once()
    org.cluster.settle()
    org.cells.run_once()
    assert org.cells.lookup(org.cell.cell_id) == changed


def test_a_newer_copy_on_another_owner_device_replaces_an_older_repair(
    make_org: Callable[..., Org], monkeypatch: pytest.MonkeyPatch
) -> None:
    org = make_org(second_device=True)
    newer = org.add_member(org.other_cells)
    org.other_cells.run_once()
    org.cluster.settle()
    org.damage(monkeypatch)
    org.cells.run_once()
    org.cluster.settle()
    for _ in range(3):
        org.now += 60
        org.other_cells.run_once()
        org.cluster.settle()
        org.cells.run_once()
        org.cluster.settle()
    assert org.cells.lookup(org.cell.cell_id) == newer
    assert org.document(org.member)[0] == newer


def test_a_retirement_of_a_live_org_is_not_adopted(make_org: Callable[..., Org]) -> None:
    org = make_org(second_device=True)
    assert org.second is not None
    retired = org.store_retired(org.second)
    org.cells.run_once()
    assert org.document(org.owner)[0].retired
    org.now += 601
    org.cells.run_once()
    org.cells.run_once()
    org.cluster.settle()
    held = org.cells.lookup(org.cell.cell_id)
    assert held is not None and not held.retired and held.revision > retired.revision
    stored, authors = org.document(org.member)
    assert stored == held and authors == (OWNER,)
    assert dict(held.params) == dict(org.cell.params)


def test_a_local_change_does_not_adopt_a_retirement_of_a_live_org(make_org: Callable[..., Org]) -> None:
    org = make_org(second_device=True)
    assert org.second is not None
    retired = org.store_retired(org.second)
    changed = org.add_member(org.cells)
    org.cells.run_once()
    assert org.document(org.owner)[0].retired
    org.now += 601
    org.cells.run_once()
    org.cells.run_once()
    held = org.cells.lookup(org.cell.cell_id)
    assert held is not None and not held.retired and held.revision > retired.revision
    assert held.members == changed.members and org.document(org.owner)[0] == held


def test_a_retirement_from_the_owners_other_device_is_adopted_after_deletion(make_org: Callable[..., Org]) -> None:
    org = make_org(second_device=True)
    org.set_state("deleted")
    org.cells.retire(org.cell.cell_id)
    org.cells.run_once()
    org.cluster.settle()
    org.other_cells.run_once()
    org.other_cells.run_once()
    held = org.other_cells.lookup(org.cell.cell_id)
    assert held is not None and held.retired
    assert org.other_cells.dirty() == frozenset()
    assert org.document(org.member)[0].retired


@pytest.mark.parametrize("held_back", ["marker-content", "tree", "marker-content-and-tree"])
def test_a_retirement_that_arrives_before_the_deletion_marker_is_kept(
    make_org: Callable[..., Org], held_back: str
) -> None:
    org = make_org(second_device=True)
    fs = org.owner.fs
    marker = fs.stat(org.space, META).doc_id
    org.cluster.drop_all()
    org.set_state("deleted")
    org.cells.retire(org.cell.cell_id)
    org.cells.run_once()
    late = {"marker-content": {marker}, "tree": {"tree"}, "marker-content-and-tree": {marker, "tree"}}[held_back]
    assert org.second is not None
    host = org.cluster.host(org.second)
    for sender, doc_id, update, vector in org.cluster.take():
        if doc_id not in late:
            host.apply_remote(doc_id, update, vector, sender)
    for _ in range(3):
        org.now += 60
        org.other_cells.run_once()
    org.cluster.settle()
    for _ in range(2):
        org.other_cells.run_once()
        org.cluster.settle()
        org.cells.run_once()
    held = org.other_cells.lookup(org.cell.cell_id)
    assert held is not None and held.retired
    assert org.document(org.member)[0].retired


@pytest.mark.parametrize("meta", ["missing", "not-json", "other-author"])
def test_an_unconfirmed_retirement_waits_without_a_write(
    make_org: Callable[..., Org], monkeypatch: pytest.MonkeyPatch, meta: str
) -> None:
    org = make_org(second_device=True)
    assert org.second is not None
    fs = org.owner.fs
    if meta == "missing":
        fs.remove(org.space, META)
    elif meta == "not-json":
        fs.write_text(org.space, META, "x", expect_version=fs.stat(org.space, META).version)
    else:
        read = fs.document_authors
        monkeypatch.setattr(fs, "document_authors", lambda space, node: (
            (OWNER, MEMBER) if node == META else read(space, node)))
    retired = org.store_retired(org.second)
    org.cells.run_once()
    org.cells.run_once()
    held = org.cells.lookup(org.cell.cell_id)
    assert held is not None and not held.retired
    assert org.document(org.owner)[0] == retired
    if meta != "other-author":
        org.set_state("deleted")
        org.cells.run_once()
        adopted = org.cells.lookup(org.cell.cell_id)
        assert adopted is not None and adopted.retired


def test_a_deleted_org_is_not_restored(make_org: Callable[..., Org]) -> None:
    org = make_org()
    org.set_state("deleted")
    org.owner.fs.remove(org.space, org.path)
    org.cells.run_once()
    org.cells.run_once()
    with pytest.raises(OrgFsError):
        org.document(org.owner)


def test_the_sole_authority_device_keeps_its_org_cell(make_org: Callable[..., Org]) -> None:
    org = make_org(second_device=True)
    org.sole = {"owner-a": True}
    other = org.add_member(org.other_cells)
    org.other_cells.run_once()
    org.cluster.settle()
    for _ in range(3):
        org.cells.run_once()
        org.cluster.settle()
        org.other_cells.run_once()
        org.now += 60
    held = org.cells.lookup(org.cell.cell_id)
    assert held is not None and held.revision == other.revision + 1
    assert held.members == org.cell.members and dict(held.params) == dict(org.cell.params)
    assert org.other_cells.lookup(org.cell.cell_id) == held
    assert org.document(org.member) == (held, (OWNER,))
    assert "cell.org_copy_refused" in org.log.names()


def test_one_of_several_authority_devices_adopts_the_change(make_org: Callable[..., Org]) -> None:
    org = make_org(second_device=True)
    other = org.add_member(org.other_cells)
    org.other_cells.run_once()
    org.cluster.settle()
    org.cells.run_once()
    assert org.cells.lookup(org.cell.cell_id) == other


def test_an_unreadable_authority_status_changes_nothing(make_org: Callable[..., Org]) -> None:
    org = make_org(second_device=True)
    org.sole = {"owner-a": None}
    other = org.add_member(org.other_cells)
    org.other_cells.run_once()
    org.cluster.settle()
    for _ in range(3):
        org.now += 60
        org.cells.run_once()
    assert org.cells.lookup(org.cell.cell_id) == org.cell
    assert org.document(org.owner)[0] == other
    org.sole = {}
    org.now += 60
    org.cells.run_once()
    assert org.cells.lookup(org.cell.cell_id) == other


def test_an_unreadable_authority_status_is_asked_for_now_and_then(
    make_org: Callable[..., Org], monkeypatch: pytest.MonkeyPatch
) -> None:
    org = make_org(second_device=True)
    asked: list[str] = []
    monkeypatch.setattr(org.cells._documents, "_sole_authority", asked.append)
    org.add_member(org.other_cells)
    org.other_cells.run_once()
    org.cluster.settle()
    for _ in range(12):
        org.cells.run_once()
        org.now += 5
    assert asked == [org.space] * 4
    assert org.log.names().count("cell.org_copy_waiting") == 1


def test_the_sole_authority_adopts_the_recorded_deletion(make_org: Callable[..., Org]) -> None:
    org = make_org(second_device=True)
    org.sole = {"owner-a": True}
    org.set_state("deleted")
    org.other_cells.retire(org.cell.cell_id)
    org.other_cells.run_once()
    org.cluster.settle()
    org.cells.run_once()
    held = org.cells.lookup(org.cell.cell_id)
    assert held is not None and held.retired


def test_two_devices_that_both_think_they_decide_do_not_write_every_pass(make_org: Callable[..., Org]) -> None:
    org = make_org(second_device=True)
    org.sole = {"owner-a": True, "owner-b": True}
    org.add_member(org.other_cells)
    for _ in range(120):
        org.cells.run_once()
        org.other_cells.run_once()
        org.cluster.settle()
        org.now += 5
    assert org.document(org.owner)[0].revision < 30


def _app(service: Any, *, isolated: bool = False) -> Any:
    return SimpleNamespace(_tailnet_service=service, network_isolated=isolated)


def _status(role: str = "authority", devices: tuple[str, ...] = ("a",), source: str = "live") -> Any:
    row = SimpleNamespace(role=role, authority_device_ids=devices)
    snapshot = SimpleNamespace(source=source, tailnet=lambda name: row if name == "net" else None)
    return SimpleNamespace(status=lambda _selection, deadline: snapshot)


def _failing(error: Exception) -> Any:
    def status(_selection: Any, deadline: float) -> Any:
        raise error

    return SimpleNamespace(status=status)


@pytest.mark.parametrize(("app", "expected"), [
    (_app(_status()), True),
    (_app(_status(devices=("a", "b"))), False),
    (_app(_status(role="member")), False),
    (_app(_status(source="unavailable")), None),
    (_app(_status(), isolated=True), False),
    (_app(None), False),
    (_app(_failing(TailnetError("none", code="MEMBERSHIP_NOT_INITIALIZED"))), None),
    (_app(_failing(TailnetError("down", code="AUTHORITY_UNAVAILABLE"))), None),
    (_app(_failing(TimeoutError())), None),
])
def test_which_status_makes_a_device_the_sole_authority(app: Any, expected: bool | None) -> None:
    assert sole_authority(app)("net") is expected
    if expected:
        assert sole_authority(app)("other") is False
