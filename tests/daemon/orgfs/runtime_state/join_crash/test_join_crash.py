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
# #2588: content can reach a joining node before the join is confirmed, by a
# broadcast that its temporary sync receives.  The tests below make that
# happen on purpose: the holder (or another device of the joiner) writes while
# ``complete_join`` has not run, and the test waits until the tree row and the
# content are committed.  The "crash" copy is the space directory at the moment
# the join marker is about to be dropped.  The read by id during the join is
# only printed: what it returns is not asserted.
"""A join that crashes after its meta landed does not complete on restart."""

from __future__ import annotations

import shutil
import threading
from pathlib import Path
from typing import Any

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.runtime import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.stores import JOIN_MARKER, join_has_local_writes
from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import document_paths

from tests.daemon.orgfs.known_spaces.support import seed_inventory
from ..support import Peer, Peers, eventually, snapshot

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


def _listed(peer: Peer) -> set[str]:
    return {info.space_id for info in peer.fs.spaces()}


def _shared_space(owner: Peer) -> str:
    space_id = owner.fs.create_space("team").space_id
    owner.fs.invite(space_id, MEMBER, "rw")
    owner.fs.write_text(space_id, "base.md", "full owner content")
    owner.sync(space_id)
    assert owner.fs.flush_broadcasts(space_id)
    return space_id


def _on_disk(root: Path, doc_id: str) -> bool:
    return any(path.exists() for path in document_paths(root, doc_id))


def _before_completion(member: Peer, space_id: str, act: Any) -> list[str]:
    """Run ``act(arrive)`` once, when the join is about to be confirmed."""

    accepted: list[str] = []
    ran: list[str] = []
    facade = member.fs
    apply_remote = facade.apply_remote
    complete_join = facade.complete_join

    def recorded(target: str, doc_id: str, *args: Any, **kwargs: Any) -> object:
        outcome = apply_remote(target, doc_id, *args, **kwargs)
        if type(outcome).__name__ == "Accepted":
            accepted.append(doc_id)
        return outcome

    def arrive(writer: Peer, name: str, text: str) -> str:
        accepted.clear()
        writer.fs.write_text(space_id, name, text)
        doc_id = writer.fs.stat(space_id, name).doc_id

        def landed() -> None:
            assert "tree" in accepted and doc_id in accepted
            assert _on_disk(member.spaces_root / space_id, doc_id)

        eventually(landed)
        return doc_id

    def completing(target: str, **kwargs: Any) -> object:
        if target == space_id and not ran:
            ran.append(target)
            act(arrive)
        return complete_join(target, **kwargs)

    facade.apply_remote = recorded
    facade.complete_join = completing
    return ran


def _read_by_id(member: Peer, space_id: str, name: str) -> str:
    answer: list[str] = []

    def read() -> None:
        try:
            answer.append(f"content {member.fs.read_text(space_id, name)[0]!r}")
        except OrgFsError as error:
            answer.append(f"refused {error.code} {error.details.get('reason')}")

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(5.0)
    return answer[0] if answer else "no answer within 5s"


def _crashed_join(
    member: Peer, space_id: str, target: Path, monkeypatch: pytest.MonkeyPatch, writes: list[tuple[Peer, str, str]]
) -> tuple[dict[str, str], dict[str, bytes | None]]:
    """Join with ``writes`` arriving early; ``target`` is the copy a crash before the marker drop leaves.

    At that moment the space is not on the list of local spaces yet: only a finished join puts it there.
    """

    documents: dict[str, str] = {}
    early_tree: dict[str, bytes | None] = {}
    listed: list[bool] = []
    known: list[bool | None] = []
    drop = OrgFsRuntime._drop_join_marker

    def act(arrive: Any) -> None:
        for path in document_paths(member.spaces_root / space_id, "tree"):
            early_tree[path.name] = path.read_bytes() if path.exists() else None
        for writer, name, text in writes:
            documents[name] = arrive(writer, name, text)
        listed.append(space_id in _listed(member))
        print(f"read by id during the join: {_read_by_id(member, space_id, writes[0][1])}")

    def capture(runtime: OrgFsRuntime, target_id: str) -> None:
        if runtime is member.runtime and target_id == space_id and not target.exists():
            shutil.copytree(member.spaces_root / space_id, target)
            known.append(runtime._is_known_space(space_id))
        drop(runtime, target_id)

    ran = _before_completion(member, space_id, act)
    with monkeypatch.context() as fault:
        fault.setattr(OrgFsRuntime, "_drop_join_marker", capture)
        member.fs.join(space_id)
    assert ran == [space_id]
    assert listed == [False] and known == [False]
    assert (target / JOIN_MARKER).is_file()
    assert all(_on_disk(target, doc_id) for doc_id in documents.values())
    return documents, early_tree


def _restart_on(member: Peer, space_id: str, copy: Path) -> Path:
    """Start on what the crash left: the copy, and a list of local spaces without the space.

    The join of the test went on after the copy was taken and put the space on the list.
    """

    member.close()
    seed_inventory(member.state_dir, replace=True)
    path = member.spaces_root / space_id
    shutil.rmtree(path)
    shutil.copytree(copy, path)
    member.open()
    return path


def _assert_refused_with_local_data(member: Peer, space_id: str) -> None:
    assert space_id not in _listed(member)
    with pytest.raises(OrgFsError) as refused:
        member.fs.space_meta(space_id)
    assert (refused.value.code, refused.value.details.get("reason")) == ("content-pending", "kept-join-incomplete")


def _assert_reads(member: Peer, space_id: str, expected: dict[str, str]) -> None:
    for name, text in expected.items():
        assert eventually(lambda name=name: member.fs.read_text(space_id, name)[0]) == text


def test_content_that_arrived_before_a_crashed_join_is_discarded(
    peers: Peers, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = peers.add("node-owner", OWNER)
    member = peers.add("node-member", MEMBER)
    space_id = _shared_space(owner)
    copy = tmp_path / "crashed" / space_id
    _crashed_join(member, space_id, copy, monkeypatch, [(owner, "late.md", "late")])
    assert not join_has_local_writes(copy, MEMBER)

    path = _restart_on(member, space_id, copy)

    assert space_id not in _listed(member)
    assert not path.exists()
    assert "orgfs.space.unfinished-discarded" in member.events.names()
    member.fs.join(space_id)
    _assert_reads(member, space_id, {"base.md": "full owner content", "late.md": "late"})


def test_a_crashed_join_keeps_a_change_by_this_member(
    peers: Peers, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = peers.add("node-owner", OWNER)
    other = peers.add("node-other", MEMBER)
    member = peers.add("node-member", MEMBER)
    space_id = _shared_space(owner)
    other.fs.join(space_id)
    copy = tmp_path / "crashed" / space_id
    writes = [(owner, "late.md", "late"), (other, "mine.md", "changed by this member")]
    _crashed_join(member, space_id, copy, monkeypatch, writes)
    assert join_has_local_writes(copy, MEMBER)

    path = _restart_on(member, space_id, copy)

    _assert_refused_with_local_data(member, space_id)
    assert snapshot(path) == snapshot(copy)
    member.fs.join(space_id)
    _assert_reads(member, space_id, {"mine.md": "changed by this member", "late.md": "late"})


def test_content_without_its_tree_row_is_kept_and_a_new_join_works(
    peers: Peers, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = peers.add("node-owner", OWNER)
    member = peers.add("node-member", MEMBER)
    space_id = _shared_space(owner)
    copy = tmp_path / "crashed" / space_id
    _documents, early_tree = _crashed_join(member, space_id, copy, monkeypatch, [(owner, "late.md", "late")])
    for name, content in early_tree.items():
        if content is None:
            (copy / name).unlink(missing_ok=True)
        else:
            (copy / name).write_bytes(content)
    assert join_has_local_writes(copy, MEMBER)

    path = _restart_on(member, space_id, copy)

    _assert_refused_with_local_data(member, space_id)
    assert snapshot(path) == snapshot(copy)
    member.fs.join(space_id)
    _assert_reads(member, space_id, {"base.md": "full owner content", "late.md": "late"})


def test_a_join_refused_after_content_arrived_leaves_nothing(peers: Peers) -> None:
    owner = peers.add("node-owner", OWNER)
    member = peers.add("node-member", MEMBER)
    space_id = _shared_space(owner)
    path = member.spaces_root / space_id
    arrived: list[bool] = []

    def removed() -> None:
        assert MEMBER not in member.fs._space(space_id).members  # noqa: SLF001 - refused by id while joining

    def act(arrive: Any) -> None:
        doc_id = arrive(owner, "late.md", "late")
        arrived.append(_on_disk(path, doc_id))
        owner.fs.remove_member(space_id, MEMBER)
        eventually(removed)

    ran = _before_completion(member, space_id, act)
    with pytest.raises(OrgFsError) as refused:
        member.fs.join(space_id)

    assert (ran, arrived) == ([space_id], [True])
    assert (refused.value.code, refused.value.details.get("reason")) == ("not-a-member", "not-invited")

    def nothing_left() -> None:
        assert space_id not in _listed(member)
        assert not list(path.glob("docs/*"))

    eventually(nothing_left)
    member.reopen()
    nothing_left()
