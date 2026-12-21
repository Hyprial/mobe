# Decisions:
# - Two real OrgFS nodes hold one owner home. Which of two concurrent writes of one map entry survives
#   depends on the random client ids, the same way for every entry of one merge. Each case therefore
#   marks two conversations with the furthest position on opposite devices, so that a position stored
#   as one overwritten entry fails in every run.
# - ``v0562_mark_read`` repeats what v0.5.6.2 writes: only the ``read_through`` entry, keeping every
#   entry it does not know. The released wheel was run against this code by hand (see the pull request).
"""The read position of one viewer never moves back when two devices mark read at once."""

from __future__ import annotations

import json
from collections.abc import Iterator

import pytest

from mobe.core.domain.messaging.interface import PersonalState
from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, Node, clone_node

PATH = "personal/block-state.blocks"
FIRST, SECOND = "group:a", "group:a:b"


class Home:
    def __init__(self) -> None:
        self.nodes = [Node(OWNER, "laptop")]
        self.space = self.nodes[0].fs.create_space("home").space_id
        self.states = [self.state(0)]
        self.mark(0, {FIRST: 1, SECOND: 1})
        self.nodes.append(clone_node(self.nodes[0], self.space, OWNER, "phone"))
        self.states.append(self.state(1))
        self.cluster = Cluster(self.space, self.nodes)

    def state(self, index: int) -> PersonalState:
        return PersonalState(lambda: (self.nodes[index].fs, self.space))

    def mark(self, index: int, positions: dict[str, int], viewer: str = OWNER) -> list[tuple[str, str]]:
        return self.states[index].mark_read(viewer, lambda: [(cid, f"m{at}", at) for cid, at in positions.items()])

    def positions(self, index: int, viewer: str = OWNER) -> tuple[int, int]:
        state = self.states[index].read(viewer)
        return state.read_through(FIRST)[0], state.read_through(SECOND)[0]

    def values(self, index: int) -> dict[str, str]:
        return json.loads(self.nodes[index].fs.read_text(self.space, PATH)[0])

    def v0562_mark_read(self, index: int, positions: dict[str, int]) -> None:
        fs = self.nodes[index].fs
        snapshot = fs.read_text_snapshot(self.space, PATH)
        values = json.loads(snapshot.content) | {
            f"read_through:{OWNER}:{cid}": json.dumps({"throughAtMs": at, "throughMessageId": f"m{at}"})
            for cid, at in positions.items()
        }
        fs.write_text(self.space, PATH, json.dumps(values), blocks=True, expect_version=snapshot.version)


@pytest.fixture
def home() -> Iterator[Home]:
    value = Home()
    try:
        yield value
    finally:
        for node in value.nodes:
            node.close()


def test_concurrent_marks_keep_the_furthest_position(home: Home) -> None:
    home.mark(0, {FIRST: 50, SECOND: 20})
    home.mark(1, {FIRST: 20, SECOND: 50})
    home.cluster.deliver()
    assert (home.positions(0), home.positions(1)) == ((50, 50), (50, 50))
    assert home.values(0) == home.values(1)


def test_a_position_replaces_the_lower_ones_of_its_conversation_only(home: Home) -> None:
    home.mark(0, {FIRST: 7, SECOND: 7}, viewer="agent:other")
    for at in range(2, 12):
        home.mark(0, {FIRST: at})
    size = len(home.values(0))
    home.cluster.deliver()
    home.mark(0, {FIRST: 30, SECOND: 30})
    home.mark(1, {FIRST: 20, SECOND: 20})
    home.cluster.deliver()
    home.mark(1, {FIRST: 40, SECOND: 40})
    home.cluster.deliver()
    assert len(home.values(0)) == size
    assert (home.positions(0), home.positions(0, "agent:other")) == ((40, 40), (7, 7))


def test_a_mark_below_the_position_changes_nothing(home: Home) -> None:
    home.mark(0, {FIRST: 50})
    before = home.values(0)
    assert home.mark(0, {FIRST: 20}) == []
    assert home.values(0) == before


def test_a_v0562_device_cannot_move_the_position_back_but_can_move_it_on(home: Home) -> None:
    home.mark(0, {FIRST: 50, SECOND: 50})
    home.v0562_mark_read(1, {FIRST: 20, SECOND: 80})
    home.cluster.deliver()
    assert home.positions(0)[0] == 50
    home.v0562_mark_read(1, {FIRST: 90, SECOND: 90})
    home.cluster.deliver()
    assert home.positions(0) == (90, 90)


def test_the_entry_v0562_reads_is_still_written(home: Home) -> None:
    home.mark(0, {FIRST: 50})
    assert json.loads(home.values(0)[f"read_through:{OWNER}:{FIRST}"]) == {"throughAtMs": 50, "throughMessageId": "m50"}
