# Decisions (slice #1667, design group-share-incremental §2.5 "兜底核对"):
# - The check must find what the cursors and the key log missed, so each fault
#   here breaks one of them and nothing else.
"""Every five minutes the share compares its records with a full read."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

from mobe.core.domain.messaging.conversations.record.blocks import update_blocks
from mobe.core.edge.adapters.storage.replicated_spaces.document.journal import BlockJournal

from .support import Share

MISSED = "group.share_missed_change"
FAILED = "group.share_check_failed"


def _later(share: Share) -> list[tuple[str, str, Any]]:
    share.clock[0] += 301
    return share.sync()


def test_a_check_without_a_difference_counts_nothing(share: Share) -> None:
    share.groups(3)
    share.seat()
    share.sync()
    share.say("one")
    _later(share)
    assert share.count(MISSED) == share.count(FAILED) == 0 and share.built() == ["first-read"]


def test_a_dropped_notice_is_found(share: Share) -> None:
    share.seat()
    share.sync()
    [watch] = share.fs._document_feed.watches
    share.patch.setattr(watch, "sink", lambda *_args: None)
    share.say("nobody is told")
    assert share.sync() == []
    [(_cid, action, data)] = _later(share)
    assert action == "snapshot" and data == share.expected()
    assert share.count(MISSED) == 1 and share.built() == ["first-read", "check"]


def test_a_disabled_key_log_is_found(share: Share) -> None:
    share.seat()
    share.sync()
    share.patch.setattr(BlockJournal, "recording", lambda _self, _doc_id, _doc: nullcontext())
    written = share.say("no key is recorded")
    assert share.sync() == []
    [(_cid, _action, data)] = _later(share)
    assert written in "".join(data) and share.count(MISSED) == 1


def test_a_commit_during_the_check_is_not_a_miss(share: Share) -> None:
    share.seat()
    share.sync()
    real, landed = type(share.log).read_status, []

    def between(log: Any, cid: str) -> Any:
        if not landed:
            landed.append(True)
            share.elsewhere(lambda: share.say("during the check"))
        return real(log, cid)

    share.patch.setattr(type(share.log), "read_status", between)
    _later(share)
    assert landed and share.count(MISSED) == share.count(FAILED) == 0
    assert "check" not in share.built()


def test_a_failed_check_is_reported_with_its_age(share: Share) -> None:
    share.seat()
    share.sync()
    _later(share)
    share.patch.setattr(type(share.log), "read_status", _refuse)
    _later(share)
    _later(share)
    ages = share.fields(FAILED)
    assert [row["sinceGoodCheckSeconds"] for row in ages] == [301, 602]
    assert all(row["groupId"] == share.cid and row["errorType"] == "OSError" for row in ages)


def _refuse(_log: Any, _cid: str) -> Any:
    raise OSError("the read failed on purpose")


def test_a_seat_line_with_an_escaped_key_is_shared_after_one_check(share: Share) -> None:
    share.sync()
    share.seat()
    [seat] = [entry for entry in share.log.read_status(share.cid).entries if entry.system and entry.system.seat]
    canonical = seat.to_line().rstrip()
    escaped = canonical.replace('"seat"', '"\\u0073eat"')
    assert escaped != canonical
    update_blocks(share.fs, share.space_id, share.cid, lambda values: values.update({seat.entry_id: escaped}))
    assert share.sync() == [] and share.sync() == []
    [(_cid, action, data)] = _later(share)
    assert action == "snapshot" and data == share.expected() and canonical in "".join(data)
    assert share.count(MISSED) == 1
