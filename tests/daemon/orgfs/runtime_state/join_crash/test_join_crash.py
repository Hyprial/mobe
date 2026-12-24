# Decisions (phase F1, item 3, design §9.2 / R5 / R6, 2026-11-25):
# - A crash during a join is taken as a byte copy of the joining node's state
#   directory at the moment its meta (with the ``space`` root) is committed
#   and before the tree arrives; a new runtime is then opened on the copy.
# - The holder deliberately fails the formal node gate (no org
#   directory and no hint resolve the owner's node), so the live join is
#   refused with ``supplier-not-member``.  Opening the crashed copy must not
#   turn that refused join into a space: ``complete_join``'s checks (this
#   node in the member table, the holder past the node gate) never ran.
# - A completed join leaves no marker behind and reopens normally.
"""A join that crashes after its meta landed does not complete on restart."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError

from ..support import Peer, Peers

OWNER = "user:owner@example"
MEMBER = "user:member@example"


def _crash_copy_after_meta(member: Peer, target: Path) -> list[bool]:
    copied: list[bool] = []
    facade = member.fs
    original = facade.apply_remote

    def apply_remote(space_id: str, doc_id: str, *args: Any, **kwargs: Any) -> object:
        outcome = original(space_id, doc_id, *args, **kwargs)
        if doc_id == "meta" and not copied:
            shutil.copytree(member.state_dir, target)
            copied.append(True)
        return outcome

    facade.apply_remote = apply_remote
    return copied


def test_a_join_crashed_after_its_meta_landed_is_discarded_on_restart(peers: Peers, tmp_path: Path) -> None:
    owner = peers.add("node-owner", OWNER)
    member = peers.add("node-member", MEMBER)
    del peers.device_owners[owner.node_id]
    space_id = owner.fs.create_space("team").space_id
    owner.fs.invite(space_id, MEMBER, "rw")
    owner.fs.write_text(space_id, "shared.md", "base")
    owner.sync(space_id)
    crashed = tmp_path / "crashed"
    copied = _crash_copy_after_meta(member, crashed / "node-member")

    with pytest.raises(OrgFsError) as refused:
        member.fs.join(space_id)
    assert (refused.value.code, refused.value.details.get("reason")) == ("not-a-member", "supplier-not-member")
    assert copied == [True]
    assert (crashed / "node-member" / "orgfs" / "spaces" / space_id).is_dir()

    restarted = Peers(crashed)
    try:
        node = restarted.add("node-member", MEMBER)
        assert space_id not in {info.space_id for info in node.fs.spaces()}
        assert not (node.spaces_root / space_id).exists()
        assert "orgfs.space.unfinished-discarded" in node.events.names()
    finally:
        restarted.close()


def test_a_completed_join_reopens_as_a_space(peers: Peers) -> None:
    owner = peers.add("node-owner", OWNER)
    member = peers.add("node-member", MEMBER)
    space_id = owner.fs.create_space("team").space_id
    owner.fs.invite(space_id, MEMBER, "rw")
    owner.sync(space_id)
    member.fs.join(space_id)

    assert [path.name for path in (member.spaces_root / space_id).iterdir() if path.name.startswith("join")] == []
    member.reopen()
    assert space_id in {info.space_id for info in member.fs.spaces()}


def _crash_during_join(peers: Peers, target: Path, stage: str) -> tuple[str, Path]:
    """A copy of the joining node after ``stage`` arrived; ``begin`` is before the first document."""

    owner = peers.add("node-owner", OWNER)
    member = peers.add("node-member", MEMBER)
    space_id = owner.fs.create_space("team").space_id
    owner.fs.invite(space_id, MEMBER, "rw")
    owner.fs.write_text(space_id, "shared.md", "base")
    owner.sync(space_id)
    original = member.fs.apply_remote

    def apply_remote(space: str, doc_id: str, *args: Any, **kwargs: Any) -> object:
        if stage == "begin" and not target.exists():
            shutil.copytree(member.state_dir, target)
        outcome = original(space, doc_id, *args, **kwargs)
        if doc_id == stage and not target.exists():
            shutil.copytree(member.state_dir, target)
        return outcome

    member.fs.apply_remote = apply_remote
    member.fs.join(space_id)
    directory = target / "orgfs" / "spaces" / space_id
    assert (directory / "space.json").is_file() and (directory / "join.pending").is_file()
    return space_id, directory


def _put(directory: Path, name: str) -> Path:
    file = directory / name
    file.parent.mkdir(exist_ok=True)
    file.write_text("written by the user")
    return file


@pytest.mark.parametrize("name", ["notes.txt", "my-folder/notes.txt", "meta.state.bak", ".join.pending.notes"])
@pytest.mark.parametrize("stage", ["begin", "meta", "tree"])
def test_a_crashed_join_with_a_file_of_the_user_is_kept_on_restart(
    peers: Peers, tmp_path: Path, stage: str, name: str
) -> None:
    space_id, directory = _crash_during_join(peers, tmp_path / "crashed" / "node-member", stage)
    file = _put(directory, name)

    restarted = Peers(tmp_path / "crashed")
    try:
        node = restarted.add("node-member", MEMBER)
        assert file.read_text() == "written by the user"
        assert "orgfs.space.unfinished-discarded" not in node.events.names()
        with pytest.raises(OrgFsError) as refused:
            node.fs.read_text(space_id, "shared.md")
        assert "Join again" in refused.value.message
    finally:
        restarted.close()


@pytest.mark.parametrize("name", ["space.json.tmp", "meta.state.tmp", "tree.state.tmp", ".join.pending.ab12_xyz.tmp"])
def test_a_crashed_join_with_only_our_own_files_is_discarded_on_restart(
    peers: Peers, tmp_path: Path, name: str
) -> None:
    _space_id, directory = _crash_during_join(peers, tmp_path / "crashed" / "node-member", "tree")
    _put(directory, name)

    restarted = Peers(tmp_path / "crashed")
    try:
        node = restarted.add("node-member", MEMBER)
        assert not directory.exists()
        assert "orgfs.space.unfinished-discarded" in node.events.names()
    finally:
        restarted.close()


def test_joining_again_keeps_a_file_of_the_user_and_works_after_a_restart(peers: Peers, tmp_path: Path) -> None:
    space_id, directory = _crash_during_join(peers, tmp_path / "crashed" / "node-member", "tree")
    late = peers.add("node-late", MEMBER)
    left = late.spaces_root / space_id
    shutil.copytree(directory, left)
    file = _put(left, "notes.txt")

    with pytest.raises(OrgFsError, match="unfinished join.*was kept.*restart the daemon, then try again"):
        late.fs.join(space_id)
    assert file.read_text() == "written by the user"
    late.reopen()
    late.fs.join(space_id)

    assert file.read_text() == "written by the user"
    assert space_id in {info.space_id for info in late.fs.spaces()}
