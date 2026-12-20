# Decisions (slice #1547, design §B.4 item 1 "成员准入改为提交时核对", slice table
# row #1547 "space actor 写入接受根版本守卫（供 #1546 使用）"):
# - The space-actor write path takes ``guards``: pairs of (path, expected
#   version) checked on the lane worker in the same space-lock hold as the
#   content commit; an expected version of ``None`` means the path must still
#   be absent.  A mismatch fails the whole write with ``stale-write`` (an
#   ``OrgFsError``, so a ``StorageError``) and commits nothing.
# - The keyword name ``guards`` on ``write_text`` is the proposed surface for
#   #1546; the interleaving case lands a root commit after the caller read the
#   root version and before its guarded write runs.
"""Guarded writes commit only while every guarded path still has its version."""

from __future__ import annotations

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.runtime.ports.storage import StorageError

from tests.daemon.orgfs.coordinator.support import OWNER, Node

ROOT = "groups/root.json"
CHILD = "groups/child.json"


def _space(node: Node) -> str:
    space_id = node.fs.create_space("team").space_id
    node.fs.mkdir(space_id, "groups")
    return space_id


def test_a_matching_guard_commits_the_write() -> None:
    node = Node(OWNER, "node-a")
    try:
        space_id = _space(node)
        root = node.fs.write_text(space_id, ROOT, '{"members":["a"]}')

        written = node.fs.write_text(space_id, CHILD, "one", guards=((ROOT, root.version),))

        assert node.fs.read_text(space_id, CHILD) == ("one", written.version)
        assert node.fs.stat(space_id, ROOT).version == root.version
    finally:
        node.close()


def test_a_root_commit_between_check_and_write_fails_the_guarded_write_with_nothing_committed() -> None:
    node = Node(OWNER, "node-a")
    try:
        space_id = _space(node)
        root = node.fs.write_text(space_id, ROOT, '{"members":["a","b"]}')
        child = node.fs.write_text(space_id, CHILD, "before")
        checked = node.fs.stat(space_id, ROOT).version
        moved = node.fs.write_text(space_id, ROOT, '{"members":["a"]}')
        assert moved.version != root.version

        with pytest.raises(OrgFsError) as raised:
            node.fs.write_text(space_id, CHILD, "after", guards=((ROOT, checked),))

        assert raised.value.code == "stale-write"
        assert isinstance(raised.value, StorageError)
        assert node.fs.read_text(space_id, CHILD) == ("before", child.version)
        assert node.fs.stat(space_id, ROOT).version == moved.version
    finally:
        node.close()


def test_a_failed_guard_creates_no_new_file() -> None:
    node = Node(OWNER, "node-a")
    try:
        space_id = _space(node)
        root = node.fs.write_text(space_id, ROOT, "v1")
        node.fs.write_text(space_id, ROOT, "v2")

        with pytest.raises(OrgFsError) as raised:
            node.fs.write_text(space_id, CHILD, "new", create_only=True, guards=((ROOT, root.version),))

        assert raised.value.code == "stale-write"
        assert "child.json" not in {info.name for info in node.fs.listdir(space_id, "groups")}
    finally:
        node.close()


def test_an_absent_guard_commits_while_the_path_is_still_absent() -> None:
    node = Node(OWNER, "node-a")
    try:
        space_id = _space(node)

        written = node.fs.write_text(space_id, CHILD, "one", guards=((ROOT, None),))

        assert node.fs.read_text(space_id, CHILD) == ("one", written.version)
    finally:
        node.close()


def test_an_absent_guard_fails_once_the_path_was_created_meanwhile() -> None:
    node = Node(OWNER, "node-a")
    try:
        space_id = _space(node)
        child = node.fs.write_text(space_id, CHILD, "before")
        created = node.fs.write_text(space_id, ROOT, '{"members":["a"]}')

        with pytest.raises(OrgFsError) as raised:
            node.fs.write_text(space_id, CHILD, "after", guards=((ROOT, None),))

        assert raised.value.code == "stale-write"
        assert node.fs.read_text(space_id, CHILD) == ("before", child.version)
        assert node.fs.stat(space_id, ROOT).version == created.version
    finally:
        node.close()


def test_malformed_guards_are_refused() -> None:
    node = Node(OWNER, "node-a")
    try:
        space_id = _space(node)
        with pytest.raises(OrgFsError) as raised:
            node.fs.write_text(space_id, CHILD, "x", guards=((ROOT,),))  # type: ignore[arg-type]
        assert raised.value.code == "invalid-argument"
        assert "child.json" not in {info.name for info in node.fs.listdir(space_id, "groups")}
    finally:
        node.close()
