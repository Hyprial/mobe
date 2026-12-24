# Decisions (slice #1667 with the member commits of #2133):
# - A manual add or remove that changes nothing leaves a ``member-op:`` block in
#   the group document.  It is no entry and no peer gets it, but the full read
#   returns it, so a record without it is a difference at every check.
# - The blocks come from the real requests where one leaves them.  Two homes
#   that disagree, and blocks in a chosen order, are written straight.
# - ``GroupLog.read_status`` stays the reference, and each wake is compared with
#   the old share as in ``test_traces``.
"""Results of manual member changes and departures are in the record like in the full read."""

from __future__ import annotations

import json
from typing import Any

import pytest

from mobe.core.domain.messaging.conversations.groups.membership import RESULT_PREFIX
from mobe.core.domain.messaging.conversations.record.blocks import block_path, update_blocks
from mobe.core.domain.messaging.interface import RecordUnavailable

from ..support import GUEST
from .test_traces import MISSED, Pair, pair as pair


def _put(pair: Pair, cid: str, operation: str, line: str | None, space: str | None = None) -> None:
    def change(values: dict[str, str]) -> None:
        values.pop(RESULT_PREFIX + operation, None)
        if line is not None:
            values[RESULT_PREFIX + operation] = line

    update_blocks(pair.fs, space or pair.share.space_id, cid, change)


def _both(pair: Pair, cid: str) -> Any:
    """The record's read, after it was found equal to the full read."""

    read = pair.share.log.indexed().read(cid).read
    assert read == pair.share.log.read_status(cid)
    return read


def _both_refuse(pair: Pair, cid: str) -> None:
    for read in (pair.share.log.read_status, pair.share.log.indexed().read):
        with pytest.raises(RecordUnavailable, match="conflicting-member-results"):
            read(cid)


def test_results_of_unchanged_requests_are_no_difference_and_are_not_sent(pair: Pair) -> None:
    cid, built = pair.share.cid, pair.share.built()
    rows = pair.share.log.read_status(cid).entries
    for key in ("again", "and again"):
        pair.share.seat(key=key)
    assert pair.wake() == []
    read = _both(pair, cid)
    assert read.entries == rows and len(read.member_results) == 2
    for operation in ("z", "m", "a"):
        _put(pair, cid, operation, operation)
        assert pair.wake() == []
    assert len(_both(pair, cid).member_results) == 5
    _put(pair, cid, "m", None)
    assert pair.wake() == [] and len(_both(pair, cid).member_results) == 4
    pair.run(620)
    assert pair.share.count(MISSED) == 0 and pair.share.built() == built


def test_different_results_in_two_homes_stop_the_share_like_before(pair: Pair) -> None:
    cid, other = pair.share.cid, pair.home()
    text, _version = pair.fs.read_text(pair.share.space_id, block_path(cid))
    pair.fs.write_text(other, block_path(cid), text, blocks=True, create_only=True)
    assert cid in pair.wake(21)
    _put(pair, cid, "x", "one")
    _put(pair, cid, "x", "two", other)
    _both_refuse(pair, cid)
    pair.run(400)
    assert cid not in pair.share.second.current()
    _put(pair, cid, "x", None, other)
    assert cid in pair.wake(5)
    assert _both(pair, cid).member_results == (("x", "one"),)
    pair.run(320)
    assert pair.share.count(MISSED) == 0


def test_results_of_a_group_without_a_seat_are_kept_and_compared(pair: Pair) -> None:
    [cid] = pair.share.groups(1)
    _put(pair, cid, "x", "one")
    assert pair.wake() == [] and not pair.share.log.indexed().read(cid).shared
    other = pair.home()
    pair.fs.write_text(other, block_path(cid), json.dumps({RESULT_PREFIX + "x": "two"}), blocks=True, create_only=True)
    _both_refuse(pair, cid)
    _put(pair, cid, "x", "one", other)
    pair.share.seat(cid, key="late")
    assert cid in pair.wake(5)
    assert _both(pair, cid).member_results == (("x", "one"),)


def test_a_departure_is_kept_by_later_messages_and_ends_with_a_new_join(pair: Pair) -> None:
    cid = pair.share.cid
    pair.share.leave()
    assert pair.wake() == [cid]
    gone = _both(pair, cid)
    assert gone.state.last_change(GUEST) == gone.entries[-1].entry_id
    assert gone.state.departures == ((GUEST, gone.entries[-1].entry_id),)
    pair.share.say("after the departure")
    pair.wake()
    assert _both(pair, cid).state == gone.state
    pair.share.seat(key="back")
    assert pair.wake() == [cid]
    back = _both(pair, cid)
    assert back.state.departures == () and back.state.last_change(GUEST) == back.entries[-1].entry_id
