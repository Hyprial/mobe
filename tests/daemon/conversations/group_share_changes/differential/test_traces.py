# Decisions (slice #1667, design group-share-incremental §6.1 "对照测试"):
# - Each case the reviewers found is one fixed trace.  The new share sends
#   through the test bus to its real peer; the old share sends to a model of
#   the same peer, which keeps a snapshot 60 s after it arrived.  Every wake
#   compares what both handed over and which groups each peer shows.
# - The cases build their groups with the store's own operations, so a plain
#   text document, a move or a removal is what the daemon would see.
"""Fixed traces: the new share sends what the old one sent, and its peer shows the same groups."""

from __future__ import annotations

from dataclasses import replace
import json
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.domain.messaging.conversations.record.blocks import block_path
from mobe.kernel import mint_group_id

from ..support import Share
from .old_sync import OldShare

VIEW_SECONDS = 60


class Pair:
    """The new share with its real peer, and the old share with a model of that peer."""

    def __init__(self, share: Share) -> None:
        self.share, self.fs = share, share.fs
        self.old: list[tuple[str, str, list[str]]] = []
        self.seen: dict[str, float] = {}
        self.before = OldShare(share.app, share.first.local, SimpleNamespace(send=self._old))
        self.homes: tuple[str, ...] = ()
        lookup = share.placement.read_spaces
        share.patch.setattr(share.placement, "read_spaces", lambda fs, authority: (*lookup(fs, authority), *self.homes))

    def _old(self, _route: Any, cid: str, action: str, data: Any) -> bool:
        self.old.append((cid, action, list(data)))
        if action == "snapshot":
            self.seen[cid] = self.share.clock[0]
        else:
            self.seen.pop(cid, None)
        return True

    def home(self) -> str:
        """A second readable home of the owner."""

        space = self.fs.create_space("second home").space_id
        self.fs.mkdir(space, "conversations")
        self.homes = (*self.homes, space)
        return space

    def text_group(self, space: str | None = None, cid: str | None = None) -> str:
        """A copy of the seated group, written as an ordinary text document."""

        cid = cid or mint_group_id()
        rows = self.share.log.read_status(self.share.cid).entries
        values = {row.entry_id: replace(row, conversation_id=cid).to_line().rstrip() for row in rows}
        self.fs.write_text(space or self.share.space_id, block_path(cid), json.dumps(values), blocks=False)
        return cid

    def wake(self, seconds: float = 0) -> list[str]:
        """One wake of each share after *seconds*; the groups the new one sent."""

        self.share.clock[0] += seconds
        new = self.share.sync()
        self.old.clear()
        self.before.sync()
        assert new == self.old
        now = self.share.clock[0]
        assert set(self.share.second.current()) == {cid for cid, at in self.seen.items() if now - at < VIEW_SECONDS}
        return [cid for cid, _action, _data in new]

    def run(self, until: float, every: float = 5) -> None:
        start = self.share.clock[0]
        while self.share.clock[0] - start < until:
            self.wake(every)


@pytest.fixture
def pair(share: Share) -> Pair:
    share.seat()
    made = Pair(share)
    made.wake()
    return made


GONE = {
    "moved": lambda fs, space, cid: fs.move(space, block_path(cid), f"{cid}.aside"),
    "trashed": lambda fs, space, cid: fs.remove(space, block_path(cid)),
    "deleted": lambda fs, space, cid: fs.remove(space, block_path(cid), permanent=True),
}


@pytest.mark.parametrize("how", GONE)
def test_a_plain_text_group_that_goes_away_is_not_shared_any_more(pair: Pair, how: str) -> None:
    cid = pair.text_group()
    assert cid in pair.wake()
    GONE[how](pair.fs, pair.share.space_id, cid)
    pair.run(620)
    assert cid not in pair.share.second.current()


@pytest.mark.parametrize("how", GONE)
def test_a_plain_text_copy_that_goes_away_leaves_the_other_home(pair: Pair, how: str) -> None:
    other = pair.home()
    cid = pair.text_group()
    pair.text_group(other, cid)
    pair.wake(21)
    GONE[how](pair.fs, other, cid)
    pair.run(100)
    assert cid in pair.share.second.current()


def test_a_home_that_never_held_the_group_costs_no_build(pair: Pair) -> None:
    pair.home()
    built = len(pair.share.built())
    pair.share.say("one")
    pair.share.say("two")
    assert pair.share.cid in pair.wake()
    assert len(pair.share.built()) == built
