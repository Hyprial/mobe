"""Who may write below ``cells/`` in an org directory space (#1689)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from mobe.core.domain.cells.interface import CELL_PATH_RULES
from mobe.core.domain.cells.runtime.layout import cell_id_from_filename
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.kernel import mint_cell_id

from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, Node, clone_node

BOB = "user:bob"
EVE = "user:eve"
ORG_DOCUMENT = "cells/org/org.json"
AGENT_DOCUMENT = "cells/agent/bob/agent.json"


class Space:
    """An org directory space with cell documents of its owner and of bob."""

    def __init__(self) -> None:
        self.owner = Node(OWNER, "owner", path_rules=CELL_PATH_RULES)
        self.id = self.owner.fs.create_space("group-acme").space_id
        for member in (BOB, EVE):
            self.owner.fs.invite(self.id, member, "rw")
        for directory in ("cells", "cells/org", "cells/agent"):
            self.owner.fs.mkdir(self.id, directory)
        self.owner.fs.write_text(self.id, ORG_DOCUMENT, "{}", create_only=True)
        self.bob = clone_node(self.owner, self.id, BOB, "bob", path_rules=CELL_PATH_RULES)
        self.bob.fs.mkdir(self.id, "cells/agent/bob")
        self.bob.fs.write_text(self.id, AGENT_DOCUMENT, "{}", create_only=True)
        self.eve = clone_node(self.bob, self.id, EVE, "eve", path_rules=CELL_PATH_RULES)
        self.eve.fs.write_text(self.id, "note.json", "{}", create_only=True)
        self.cluster = Cluster(self.id, [self.owner, self.bob, self.eve])
        self.cluster.settle()


@pytest.fixture
def space() -> Iterator[Space]:
    made = Space()
    yield made
    for node in made.cluster.nodes.values():
        node.close()


@pytest.fixture
def keep() -> Iterator[Callable[[Node], Node]]:
    """Closes the nodes a test makes itself."""

    made: list[Node] = []

    def kept(node: Node) -> Node:
        made.append(node)
        return node

    yield kept
    for node in made:
        node.close()


def changes(fs: Any, space: str, document: str) -> dict[str, Callable[[], object]]:
    parent, _, name = document.rpartition("/")
    row = f"id:{fs.stat(space, document).node_id}"
    folder = f"id:{fs.stat(space, parent).node_id}"
    note = f"id:{fs.stat(space, 'note.json').node_id}"
    version = fs.stat(space, document).version
    return {
        "write": lambda: fs.write_text(space, document, "[]", expect_version=version),
        "write-id": lambda: fs.write_text(space, row, "[]", expect_version=version),
        "create": lambda: fs.write_text(space, f"{parent}/extra.json", "{}", create_only=True),
        "create-id": lambda: fs.write_text(space, f"{folder}/extra.json", "{}", create_only=True),
        "mkdir": lambda: fs.mkdir(space, f"{parent}/extra"),
        "remove": lambda: fs.remove(space, document),
        "remove-id": lambda: fs.remove(space, row),
        "purge-id": lambda: fs.remove(space, row, permanent=True),
        "rename": lambda: fs.move(space, document, f"{parent}/{name}2"),
        "move-out-id": lambda: fs.move(space, row, "elsewhere.json"),
        "move-in-id": lambda: fs.move(space, note, folder),
        "move-parent-id": lambda: fs.move(space, folder, "elsewhere"),
        "remove-parent-id": lambda: fs.remove(space, folder),
        "purge-parent-id": lambda: fs.remove(space, folder, permanent=True),
    }


CHANGES = sorted((
    "write", "write-id", "create", "create-id", "mkdir", "remove", "remove-id", "purge-id", "rename",
    "move-out-id", "move-in-id", "move-parent-id", "remove-parent-id", "purge-parent-id",
))


@pytest.mark.parametrize("document", [ORG_DOCUMENT, AGENT_DOCUMENT])
@pytest.mark.parametrize("change", CHANGES)
def test_another_member_is_refused(space: Space, document: str, change: str) -> None:
    available = changes(space.eve.fs, space.id, document)
    assert sorted(available) == CHANGES
    with pytest.raises(OrgFsError) as refused:
        available[change]()
    assert refused.value.code == "protected-path"


@pytest.mark.parametrize("change", CHANGES)
def test_the_path_owner_is_accepted(space: Space, change: str) -> None:
    changes(space.bob.fs, space.id, AGENT_DOCUMENT)[change]()


def test_the_space_owner_cannot_write_a_members_agents(space: Space) -> None:
    with pytest.raises(OrgFsError) as refused:
        space.owner.fs.write_text(space.id, "cells/agent/bob/extra.json", "{}", create_only=True)
    assert refused.value.code == "protected-path"


def test_a_document_of_the_old_layout_stays_open(space: Space) -> None:
    path = f"cells/agent/{mint_cell_id()}.json"
    assert cell_id_from_filename(path.rpartition("/")[2]) is not None
    space.eve.fs.write_text(space.id, path, "{}", create_only=True)
    space.cluster.settle()
    space.bob.fs.remove(space.id, path)


@pytest.mark.parametrize("path", ["cells", "cells/agent", "cells/org"])
@pytest.mark.parametrize("who", ["owner", "eve"])
@pytest.mark.parametrize("change", ["move", "remove", "purge"])
def test_the_shared_directories_stay(space: Space, path: str, who: str, change: str) -> None:
    space.owner.fs.remove(space.id, ORG_DOCUMENT)
    space.bob.fs.remove(space.id, "cells/agent/bob")
    space.cluster.settle()
    fs = getattr(space, who).fs
    change_it = {
        "move": lambda: fs.move(space.id, path, "elsewhere"),
        "remove": lambda: fs.remove(space.id, path),
        "purge": lambda: fs.remove(space.id, path, permanent=True),
    }[change]
    with pytest.raises(OrgFsError) as refused:
        change_it()
    assert refused.value.code == "protected-path"


@pytest.mark.parametrize("path", ["cells", "cells/agent", "cells/org"])
def test_only_the_space_owner_removes_an_empty_double(keep: Callable[[Node], Node], path: str) -> None:
    owner = keep(Node(OWNER, "owner", path_rules=CELL_PATH_RULES))
    space = owner.fs.create_space("group-acme").space_id
    owner.fs.invite(space, EVE, "rw")
    parent, _, name = path.rpartition("/")
    if parent:
        owner.fs.mkdir(space, parent)
    eve = keep(clone_node(owner, space, EVE, "eve", path_rules=CELL_PATH_RULES))
    cluster = Cluster(space, [owner, eve])
    for node in (owner, eve):
        node.fs.mkdir(space, path)
    cluster.settle()

    def doubles(node: Node) -> list[str]:
        rows = node.fs.listdir(space, parent or "id:root")
        return [f"id:{row.node_id}" for row in rows if row.name == name]

    used, spare = doubles(owner)
    owner.fs.mkdir(space, f"{used}/owner")
    for fs, target in ((eve.fs, spare), (owner.fs, used)):
        with pytest.raises(OrgFsError) as refused:
            fs.remove(space, target)
        assert refused.value.code == "protected-path"
    owner.fs.remove(space, spare)
    cluster.settle()
    assert doubles(owner) == doubles(eve) == [used]
    with pytest.raises(OrgFsError):
        owner.fs.remove(space, used)


def test_other_spaces_have_no_cell_rules(keep: Callable[[Node], Node]) -> None:
    owner = keep(Node(OWNER, "owner", path_rules=CELL_PATH_RULES))
    space = owner.fs.create_space("notes").space_id
    owner.fs.mkdir(space, "cells")
    owner.fs.move(space, "cells", "elsewhere")


def test_storage_adapter_holds_no_cell_paths() -> None:
    storage_root = Path(__file__).resolve().parents[4] / "src/mobe/core/edge/adapters/storage"
    files = sorted(storage_root.rglob("*.py"))
    assert files
    hits = [
        f"{path.relative_to(storage_root)}:{number}"
        for path in files
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if "cells/agent" in line or "cells/org" in line
    ]
    assert hits == [], hits
