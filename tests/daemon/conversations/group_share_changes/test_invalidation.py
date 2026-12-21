# Decisions (slice #1667, design group-share-incremental §2.5):
# - One test per row of the design's table.  Rows that the storage tests
#   already prove (which notice a commit gives) are proven here only by what
#   the share does after them.
"""Every change that must reach the peer reaches it, and only once."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from mobe.core.app.application.messaging.direct_users import peer
from mobe.core.app.application.messaging.inbox_surface.groups.remote import seats
from mobe.core.domain.messaging.conversations.record.blocks import append_blocks, update_blocks
from mobe.core.app.composition.cells import CellSpaces
from mobe.kernel import mint_group_id
from tests.daemon.orgfs.coordinator.support import Cluster, Node

from .support import GUEST, Counts, Share


def _actions(share: Share) -> list[str]:
    return [action for _cid, action, _data in share.sync()]


@pytest.fixture
def shared(share: Share) -> Share:
    share.seat()
    share.say("first")
    assert _actions(share) == ["snapshot"]
    return share


def _routes(share: Share, change: Any) -> None:
    lookup = seats.routes_for

    def changed(app: Any, **options: Any) -> list[Any]:
        return [change(route) for route in lookup(app, **options)]

    share.patch.setattr(seats, "routes_for", changed)
    share.patch.setattr(peer, "routes_for", changed)


def test_the_authority_device_alone_changes(shared: Share) -> None:
    pins = [route.pin for route in seats.routes_for(shared.app)]
    _routes(shared, lambda route: replace(route, view={**route.view, "authorityDeviceId": "node-b"}))
    assert [route.pin for route in seats.routes_for(shared.app)] == pins
    counts = Counts(shared)
    with counts.counted():
        actions = _actions(shared)
    assert actions == ["withdraw"] and counts.reads == 0


@pytest.mark.parametrize("field", ["owner", "addedAt"])
def test_the_seat_of_the_peer_changes(shared: Share, field: str) -> None:
    _routes(shared, lambda route: replace(route, peer={**route.peer, field: "other"}))
    assert _actions(shared) == ["withdraw"]


def test_a_new_roster_revision_sends_again_without_a_read(shared: Share) -> None:
    _routes(shared, lambda route: replace(route, view={**route.view, "revision": "b" * 64}))
    counts = Counts(shared)
    with counts.counted():
        shared.first.sync()
    assert counts.reads == 0 and counts.projected > 0
    assert [action for _cid, action, _data in shared.sent] == ["snapshot"] * 2


def test_a_delete_only_change_is_sent(shared: Share) -> None:
    gone = shared.say("to be removed")
    shared.sync()
    update_blocks(shared.fs, shared.space_id, shared.cid, lambda values: values.pop(gone) and None)
    [(_cid, action, data)] = shared.sync()
    assert action == "snapshot" and data == shared.expected() and gone not in "".join(data)


def test_a_change_after_the_instance_was_replaced_is_sent(shared: Share) -> None:
    doc_id = shared.fs.stat(shared.space_id, shared.path()).doc_id
    with shared.fs._space_lock(shared.space_id):
        shared.fs._registry(shared.space_id).export_and_swap(doc_id)
    shared.say("after the swap")
    [(_cid, action, data)] = shared.sync()
    assert action == "snapshot" and data == shared.expected()
    assert shared.built() == ["first-read"]


def test_an_edit_reaches_the_peer(shared: Share) -> None:
    message = shared.say("before the edit")
    shared.sync()
    _edit(shared, message, "after the edit")
    [(_cid, action, data)] = shared.sync()
    assert action == "snapshot" and data == shared.expected()


def _edit(share: Share, message: str, text: str) -> None:
    from mobe.core.domain.messaging.conversations.record.kinds import EDIT_KEY_PREFIX, BlockEdit

    entry = next(row for row in share.log.read_status(share.cid).entries if row.entry_id == message)
    line = BlockEdit(message, entry.sender, text, entry.created_at_ms + 1).to_wire()
    update_blocks(share.fs, share.space_id, share.cid, lambda values: values.update({EDIT_KEY_PREFIX + message: line}))


def test_a_moved_deleted_and_restored_document(shared: Share) -> None:
    path = shared.path()
    node_id = shared.fs.stat(shared.space_id, path).node_id
    shared.fs.move(shared.space_id, path, "aside.blocks")
    assert shared.sync() == []
    shared.fs.move(shared.space_id, "aside.blocks", path)
    shared.clock[0] += 21
    assert _actions(shared) == ["snapshot"]
    shared.fs.remove(shared.space_id, path)
    assert shared.sync() == []
    shared.fs.restore(shared.space_id, f"id:{node_id}")
    shared.clock[0] += 21
    assert _actions(shared) == ["snapshot"]


def test_a_removed_parent_directory(shared: Share) -> None:
    node_id = shared.fs.stat(shared.space_id, "conversations").node_id
    shared.fs.remove(shared.space_id, "conversations")
    assert shared.sync() == []
    shared.fs.restore(shared.space_id, f"id:{node_id}")
    shared.clock[0] += 21
    assert _actions(shared) == ["snapshot"]


def test_a_metadata_change_lists_once_and_reads_no_text(shared: Share) -> None:
    others = shared.groups(5)
    shared.sync()
    shared.fs.update_space_meta(shared.space_id, {"note": "x"})
    counts = Counts(shared)
    with counts.counted():
        shared.first.sync()
    assert counts.listings == 1 and counts.reads == len(others) + 1
    assert (counts.bytes, counts.parsed, counts.projected) == (0, 0, 0)


def _with_home(share: Share, extra: str) -> None:
    lookup = share.placement.read_spaces
    share.patch.setattr(share.placement, "read_spaces", lambda fs, authority: (*lookup(fs, authority), extra))


def test_a_home_without_the_document_does_not_build_again(shared: Share) -> None:
    _with_home(shared, shared.fs.create_space("empty").space_id)
    shared.sync()
    built = shared.built()
    for text in ("one", "two"):
        shared.say(text)
        assert _actions(shared) == ["snapshot"]
    assert shared.built() == built


def test_a_copy_that_has_not_arrived_blocks_the_withdraw(shared: Share) -> None:
    extra = shared.fs.create_space("copy").space_id
    shared.fs.mkdir(extra, "conversations")
    values, _version = shared.fs.read_text(shared.space_id, shared.path())
    shared.fs.write_text(extra, shared.path(), values, blocks=True, create_only=True)
    shared.leave()
    covered = shared.fs._content_covered
    _with_home(shared, extra)
    shared.patch.setattr(
        shared.fs, "_content_covered",
        lambda space, node: covered(space, node) if space.info.space_id != extra else False,
    )
    shared.fs._registry(extra).snapshots.clear()
    assert shared.sync() == [] and shared.log.indexed().read(shared.cid).read == shared.log.read_status(shared.cid)
    shared.patch.setattr(shared.fs, "_content_covered", covered)
    shared.fs.update_space_meta(extra, {"note": "arrived"})
    assert _actions(shared) == ["withdraw"]


def test_another_home_joins_the_union(shared: Share) -> None:
    extra = shared.fs.create_space("copy").space_id
    shared.fs.mkdir(extra, "conversations")
    values, _version = shared.fs.read_text(shared.space_id, shared.path())
    shared.fs.write_text(extra, shared.path(), values, blocks=True, create_only=True)
    shared.sync()
    late = shared.say("only in the first home")
    _with_home(shared, extra)
    [(_cid, action, data)] = shared.sync()
    assert action == "snapshot" and late in "".join(data) and data == shared.expected()


def test_content_that_has_not_arrived_blocks_the_withdraw(shared: Share) -> None:
    covered = shared.fs._content_covered
    shared.leave()
    shared.patch.setattr(shared.fs, "_content_covered", lambda space, node: False)
    shared.fs._registry(shared.space_id).snapshots.clear()
    assert shared.sync() == [] and not shared.log.read_status(shared.cid).entries
    assert not shared.log.indexed().read(shared.cid).shared
    shared.patch.setattr(shared.fs, "_content_covered", covered)
    shared.fs.update_space_meta(shared.space_id, {"note": "arrived"})
    assert _actions(shared) == ["withdraw"]


def test_a_refused_snapshot_is_sent_again(shared: Share) -> None:
    recorded = shared.first.channel.send
    shared.say("second")
    shared.patch.setattr(shared.first.channel, "send", lambda *args: bool(recorded(*args)) and False)
    assert _actions(shared) == ["snapshot"] and _actions(shared) == ["snapshot"]
    shared.patch.setattr(shared.first.channel, "send", recorded)
    assert _actions(shared) == ["snapshot"] and _actions(shared) == []


def test_a_received_snapshot_looks_up_one_document(shared: Share) -> None:
    lines = shared.expected()
    counts = Counts(shared)
    with counts.counted():
        assert not shared.first.receive(shared.route, shared.cid, "snapshot", lines)
    assert counts.listings == 0
    assert GUEST in "".join(lines)


@pytest.fixture
def other_device(shared: Share) -> Iterator[Any]:
    """A home of the same owner on another device, holding its own shared group."""

    device = Node(shared.fs.author, "node-z")
    home = CellSpaces(device.fs).private_space(shared.fs.author).space_id
    device.fs.mkdir(home, "conversations")
    cid = mint_group_id()
    rows = shared.log.read_status(shared.cid).entries
    lines = [replace(row, conversation_id=cid).to_line().rstrip() for row in rows]
    append_blocks(device.fs, home, cid, {row.entry_id: line for row, line in zip(rows, lines, strict=True)})
    shared.fs.begin_join(home)
    Cluster(home, [device, SimpleNamespace(fs=shared.fs, node_id="node-y")]).settle()
    yield SimpleNamespace(home=home, cid=cid)
    device.close()


def test_a_home_whose_join_is_confirmed_is_shared_at_the_next_wake(shared: Share, other_device: Any) -> None:
    assert shared.sync() == [] and shared.log.indexed().groups() == (shared.cid,)
    shared.fs.complete_join(other_device.home)
    assert set(shared.log.indexed().groups()) == {shared.cid, other_device.cid}
    [(cid, action, data)] = shared.sync()
    assert (cid, action) == (other_device.cid, "snapshot") and data == shared.expected(other_device.cid)
    assert shared.count("group.share_missed_change") == 0


def test_a_home_that_was_purged_is_not_shared_at_the_next_wake(shared: Share, other_device: Any) -> None:
    shared.fs.complete_join(other_device.home)
    assert [cid for cid, _action, _data in shared.sync()] == [other_device.cid]
    assert shared.fs.detach_space(other_device.home)
    assert shared.log.indexed().groups() == (shared.cid,)
    assert not shared.log.indexed().read(other_device.cid).shared
    shared.clock[0] += 21
    assert [cid for cid, _action, _data in shared.sync()] == [shared.cid]
    assert shared.count("group.share_missed_change") == 0
