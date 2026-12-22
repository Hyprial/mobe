# Decisions (slice #1667, design group-share-incremental §2.3, §6.1 "第一个席位", "共用索引"):
# - ``GroupLog.read_status`` is the old full read and stays the reference: a
#   record of the index must equal it, and a snapshot must be the same bytes.
# - Building is one function whatever the reason, so each reason is checked by
#   the ``group.index_built`` event and by the result.
"""One shared, incrementally refreshed record per group."""

from __future__ import annotations

from dataclasses import replace
import threading
import time
from typing import Any

import pytest

from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange
from mobe.core.domain.messaging.conversations.record.blocks import update_blocks
from mobe.core.domain.messaging.interface import RecordUnavailable
from mobe.kernel import mint_group_id
from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.edge.adapters.storage.replicated_spaces.document import journal
from tests.daemon.conversations.conversation_support import FlakyOrgFs
from tests.daemon.orgfs.space_reads.support import SpaceLockProbe, start

from .support import Counts, Share


def _snapshot(share: Share, cid: str | None = None) -> list[str]:
    [(sent_cid, action, data)] = share.sync()
    assert (sent_cid, action) == (cid or share.cid, "snapshot")
    return data


def test_the_first_seat_builds_once_and_the_next_message_does_not(share: Share) -> None:
    share.fill(share.cid, 1000)
    assert share.sync() == [] and share.built() == []
    share.seat()
    counts = Counts(share)
    with counts.counted():
        data = _snapshot(share)
    assert share.built() == ["first-seat"]
    assert counts.parsed == len(share.log.read_status(share.cid).entries) + 1
    assert data == share.expected()
    share.say("next")
    with counts.counted():
        data = _snapshot(share)
    assert counts.parsed == 1 and share.built() == ["first-seat"]
    assert data == share.expected()


def test_a_commit_during_the_build_is_in_the_next_read(share: Share) -> None:
    share.sync()
    share.seat()
    real, landed = share.fs.read_blocks_since, []

    def between(*args: Any) -> Any:
        result = real(*args)
        if result.full and not landed:
            landed.append(share.elsewhere(lambda: share.say("landed during the build")))
        return result

    share.patch.setattr(share.fs, "read_blocks_since", between)
    share.sync()
    assert landed and share.built() == ["first-seat"]
    share.sync()
    assert share.built() == ["first-seat"]
    record = share.log.indexed().read(share.cid)
    assert record.read == share.log.read_status(share.cid)
    assert landed[0] in {entry.entry_id for entry in record.read.entries}


def test_a_restart_builds_from_the_text_of_the_seat_search(share: Share) -> None:
    share.seat()
    share.fill(share.cid, 50)
    counts = Counts(share)
    with counts.counted():
        data = _snapshot(share)
    assert share.built() == ["first-read"] and counts.reads == 1
    assert data == share.expected()


def test_a_new_ledger_generation_builds_again(share: Share) -> None:
    share.seat()
    share.sync()
    registry = share.fs._registry(share.space_id)
    with share.fs._space_lock(share.space_id):
        share.fs._require_rebuild(share.fs._space(share.space_id), registry)
        share.fs._deliver_changes(share.space_id)
    share.say("after the rebuild")
    data = _snapshot(share)
    assert share.built() == ["first-read", "cursor"] and data == share.expected()


def test_a_deleted_seat_drops_the_entries_and_a_new_one_builds_again(share: Share) -> None:
    share.seat()
    share.sync()
    [seat] = [entry for entry in share.log.read_status(share.cid).entries if entry.system and entry.system.seat]
    remove = _editor(share)
    remove({seat.entry_id: None})
    assert share.sync() == []
    record = share.log.indexed().read(share.cid)
    assert record.read is None and not record.shared
    share.say("without a seat")
    share.sync()
    assert share.built() == ["first-read"]
    remove({seat.entry_id: seat.to_line().rstrip()})
    data = _snapshot(share)
    assert share.built() == ["first-read", "first-seat"] and data == share.expected()


def test_leaving_keeps_the_entries_and_withdraws(share: Share) -> None:
    share.seat()
    share.sync()
    share.leave()
    assert [action for _cid, action, _data in share.sync()] == ["withdraw"]
    assert share.log.indexed().read(share.cid).shared
    assert share.sync() == []


def test_threads_reading_one_group_read_the_change_once(share: Share) -> None:
    share.seat()
    share.sync()
    share.say("one")
    reads, real = [], share.fs.read_blocks_since
    gate = threading.Barrier(6)

    def counted(*args: Any) -> Any:
        reads.append(args)
        time.sleep(0.05)
        return real(*args)

    def read() -> Any:
        gate.wait(5)
        return share.log.indexed().read(share.cid)

    share.patch.setattr(share.fs, "read_blocks_since", counted)
    boxes = [start(read)[1] for _ in range(6)]
    assert all(box.finished.wait(5) and box.error is None for box in boxes)
    assert len(reads) == 1
    assert all(box.value is boxes[0].value for box in boxes)
    assert boxes[0].value.read == share.log.read_status(share.cid)


def test_a_read_after_a_write_contains_the_write(share: Share) -> None:
    share.seat()
    for index in range(20):
        written = share.say(f"message {index}")
        assert share.log.indexed().read(share.cid).read.entries[-1].entry_id == written


def test_a_commit_during_a_refresh_is_not_lost(share: Share) -> None:
    share.seat()
    share.sync()
    share.say("first")
    real, landed = share.fs.read_blocks_since, []

    def between(*args: Any) -> Any:
        result = real(*args)
        if not landed:
            landed.append(True)
            share.elsewhere(lambda: share.say("second"))
        return result

    share.patch.setattr(share.fs, "read_blocks_since", between)
    share.sync()
    share.sync()
    assert share.log.indexed().read(share.cid).read == share.log.read_status(share.cid)
    assert share.sync() == [] and share.sent == []


def test_a_cold_read_equals_the_full_read_for_every_kind_of_group(share: Share) -> None:
    share.seat()
    share.fill(share.cid, 5)
    record = share.log.indexed().read(share.cid)
    assert record.shared and record.read == share.log.read_status(share.cid)
    [plain] = share.groups(1)
    assert not share.log.indexed().read(plain).shared
    missing = share.cid[:-1] + ("0" if share.cid[-1] != "0" else "1")
    assert not share.log.indexed().read(missing).shared
    assert not share.log.holds(missing) and share.log.holds(plain)


def test_a_failed_read_keeps_the_record_and_is_tried_again(share: Share) -> None:
    share.seat()
    share.sync()
    share.say("one")
    real = share.fs.read_blocks_since

    def refuse(*_args: Any) -> Any:
        raise OSError("the read failed on purpose")

    share.patch.setattr(share.fs, "read_blocks_since", refuse)
    with pytest.raises(RecordUnavailable):
        share.log.indexed().read(share.cid)
    assert share.sync() == [] and share.sync() == []
    share.patch.setattr(share.fs, "read_blocks_since", real)
    assert _snapshot(share) == share.expected()
    assert share.built() == ["first-read"]


def test_a_key_log_that_overflowed_builds_again(share: Share) -> None:
    share.seat()
    share.sync()
    share.patch.setattr(journal, "KEYS_PER_DOCUMENT", 3)
    share.fill(share.cid, 10)
    data = _snapshot(share)
    assert share.built() == ["first-read", "cursor"] and data == share.expected()


def test_a_child_conversation_is_never_shared(share: Share) -> None:
    child, root = mint_group_id(), share.log.read_status(share.cid).state
    share.log.associate(child, share.cid, "side", root.created_by, root.created_at_ms)
    share.seat()
    assert share.log.read_status(child).group_id == share.cid
    assert [cid for cid, _action, _data in share.sync()] == [share.cid]
    assert not share.log.indexed().read(child).shared
    [seat] = [entry for entry in share.log.read_status(share.cid).entries if entry.system and entry.system.seat]
    copied = replace(seat, conversation_id=child).to_line().rstrip()
    update_blocks(share.fs, share.space_id, child, lambda values: values.update({seat.entry_id: copied}))
    assert not share.log.indexed().read(child).shared


def test_a_new_facade_starts_with_an_empty_index_and_its_own_watch(share: Share) -> None:
    share.seat()
    share.sync()
    old, new = share.fs, LocalOrgFs(
        author=share.fs.author,
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry),
    )
    share.placement._fs = new
    assert not share.log.indexed().read(share.cid).shared
    assert share.sync() == []
    assert old._document_feed.watches == () and len(new._document_feed.watches) == 1
    share.placement._fs = old
    share.clock[0] += 21
    assert _snapshot(share) == share.expected()


def test_a_facade_without_notices_is_read_in_full_on_every_wake(share: Share) -> None:
    share.placement._fs = FlakyOrgFs(share.fs)
    share.seat()
    share.say("one")
    assert _snapshot(share) == share.expected()
    share.say("two")
    assert _snapshot(share) == share.expected()
    share.clock[0] += 301
    assert _snapshot(share) == share.expected()
    assert share.built() == [] and share.fs._document_feed.watches == ()


def test_the_index_is_read_without_the_space_lock_and_told_without_its_locks(share: Share) -> None:
    share.seat()
    share.sync()
    probe = SpaceLockProbe(share.fs, share.space_id)
    read, held = share.index.read, []

    def outside(*args: Any) -> Any:
        held.append(probe.held_here())
        return read(*args)

    share.patch.setattr(share.index, "read", outside)
    feed = share.index.feed(share.fs)
    with feed.locked(share.cid):
        share.elsewhere(lambda: share.say("while a reader refreshes"))
    share.sync()
    assert held and not any(held)


def _editor(share: Share) -> Any:
    def edit(changes: dict[str, str | None]) -> None:
        def change(values: dict[str, str]) -> None:
            for key, value in changes.items():
                if value is None:
                    values.pop(key, None)
                else:
                    values[key] = value

        update_blocks(share.fs, share.space_id, share.cid, change)

    return edit


def test_a_closed_placement_ends_the_watch(share: Share) -> None:
    share.sync()
    assert len(share.fs._document_feed.watches) == 1
    share.placement.close()
    assert share.fs._document_feed.watches == ()
    assert exchange.CHECK_SECONDS == 300
