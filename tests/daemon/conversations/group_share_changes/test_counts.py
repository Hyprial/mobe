# Decisions (slice #1667, design group-share-incremental §6.1):
# - Counts are the pass line, not time.  The same four numbers must come out
#   for a short and a long group, in a small and a large home.
# - Projected rows still grow with the visible history of a shared group; the
#   design accepts that until #1681 replaces the snapshot.
"""What one wake of the share costs, in entries, bytes, locks and groups."""

from __future__ import annotations

import pytest

from .support import Counts, Share


def _one_message(share: Share, counts: Counts, length: int, homes: int, *, seated: bool) -> Counts:
    others = share.groups(homes - 1)
    if seated:
        share.seat()
    share.fill(share.cid, length)
    share.sync()
    share.sync()
    share.say("new")
    built = share.built()
    with counts.counted():
        share.first.sync()
    assert share.built() == built and len(others) == homes - 1
    return counts


@pytest.mark.parametrize("homes", [20, 500])
@pytest.mark.parametrize("length", [10, 1000])
def test_a_message_in_a_group_without_a_seat(share: Share, length: int, homes: int) -> None:
    done = _one_message(share, Counts(share), length, homes, seated=False)
    assert (done.parsed, done.projected, done.reads, done.listings, done.groups) == (0, 0, 1, 0, 1)
    assert 0 < done.bytes < 2000
    assert done.holds == 1


@pytest.mark.parametrize("homes", [20, 500])
@pytest.mark.parametrize("length", [10, 1000])
def test_a_message_in_a_shared_group(share: Share, length: int, homes: int) -> None:
    done = _one_message(share, Counts(share), length, homes, seated=True)
    assert (done.parsed, done.reads, done.listings, done.groups) == (1, 1, 0, 1)
    assert done.projected == len(share.expected())
    assert 0 < done.bytes < 2000
    assert done.holds == 1


def test_an_idle_wake_does_nothing_and_a_resend_only_projects(share: Share) -> None:
    share.groups(3)
    share.seat()
    share.fill(share.cid, 20)
    counts = Counts(share)
    snapshot = share.sync()
    assert [action for _cid, action, _data in snapshot] == ["snapshot"]
    with counts.counted():
        share.first.sync()
    assert (counts.parsed, counts.projected, counts.reads, counts.bytes, counts.listings, counts.holds) == (0,) * 6
    share.clock[0] += 21
    with counts.counted():
        share.sent.clear()
        share.first.sync()
    assert share.sent == snapshot
    assert counts.projected == len(snapshot[0][2])
    assert (counts.reads, counts.bytes, counts.listings) == (0, 0, 0)
