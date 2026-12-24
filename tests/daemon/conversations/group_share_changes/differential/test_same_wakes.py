# Decisions (slice #1667, design group-share-incremental §6.1 "对照测试"):
# - Both shares read one store and one clock, and each has its own channel that
#   records what it is given.  The same wake gives both the same answer.
# - Entries are written straight to the log: the requests are tested elsewhere,
#   and a seat or a removal must also appear where no request would put it.
# - A read fails only for a group that has just changed.  A group without a
#   change is not read any more, so a failing store no longer stops its resend
#   until the next check cannot read it either.  That is the one intended
#   difference; ``test_a_resend_needs_no_read`` states it, and ``test_traces``
#   shows where it ends.
# - A second home with copies of some groups comes and goes, because a home whose
#   content has not arrived must hold back a withdraw.
# - The seed and the operations are in the assertion, so a failure can be run
#   again.
# - Plain text groups, a rename between two group paths, a moved parent and a
#   copy whose earlier row has no seat came from the second review.  While the
#   parent is aside nothing writes, so no write creates the directory again.
#   Fixed cases of each, and a real join, purge and reopen, are in
#   ``test_traces``.
# - Results of member requests (``member-op:`` blocks, #2133) are an extra
#   operation with seeds of its own, so the first 24 seeds stay the same runs.
"""Random operations: every wake hands the channel what the old share would have."""

from __future__ import annotations

from collections import Counter
import json
from dataclasses import replace
from random import Random
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.application.messaging.inbox_surface.groups.remote import seats
from mobe.core.domain.messaging.conversations.groups.membership import RESULT_PREFIX
from mobe.core.domain.messaging.conversations.record.blocks import block_path, update_blocks
from mobe.core.domain.messaging.conversations.record.kinds import EDIT_KEY_PREFIX, BlockEdit
from mobe.core.domain.messaging.interface import EVENT_MEMBER_ADDED, SystemEvent
from mobe.kernel import mint_group_id

from ..support import GUEST, Share
from .old_sync import OldShare

STEPS = 70
EVENT_MEMBER_REMOVED = "member-removed"


class World:
    def __init__(self, share: Share, seed: int, extra: tuple[str, ...] = ()) -> None:
        self.share, self.random, self.extra = share, Random(seed), extra
        self.fs, self.log = share.fs, share.log
        share.seat()
        share.fill(share.cid, 1)
        rows = self.log.read_status(share.cid).entries
        self.created = rows[0]
        self.joined = next(row for row in rows if row.system and row.system.seat)
        self.spoken = next(row for row in rows if not row.system)
        self.serial = 0
        self.groups, self.aside, self.removed = [share.cid], [], []
        self.texts: list[str] = []
        self.renamed: list[tuple[str, str]] = []
        self.parent_aside = False
        self.failing: set[str] = set()
        self.waiting: set[str] = set()
        self.base_route = share.route
        self.routes = [self.base_route]
        self.answers: dict[str, Any] = {}
        self.trail: list[str] = []
        self.kinds: Counter[str] = Counter()
        patch = share.patch
        patch.setattr(seats, "routes_for", lambda app, **options: list(self.routes))
        self.other = self.fs.create_space("other home").space_id
        self.fs.mkdir(self.other, "conversations")
        self.homes: tuple[str, ...] = ()
        lookup = share.placement.read_spaces
        patch.setattr(share.placement, "read_spaces", lambda fs, authority: (*lookup(fs, authority), *self.homes))
        self.new, self.old = [], []
        patch.setattr(share.first.channel, "send", self._channel(self.new))
        self.before = OldShare(share.app, share.first.local, SimpleNamespace(send=self._channel(self.old)))
        text, since, covered = self.fs.read_text, self.fs.read_blocks_since, self.fs._content_covered

        def failing(real: Any) -> Any:
            def read(space: str, path: Any, *rest: Any) -> Any:
                if any(path == block_path(cid) for cid in self.failing):
                    raise OSError("the read failed on purpose")
                return real(space, path, *rest)

            return read

        patch.setattr(self.fs, "read_text", failing(text))
        patch.setattr(self.fs, "read_blocks_since", failing(since))
        patch.setattr(self.fs, "_content_covered",
                      lambda space, node: False if node.doc_id in self.waiting else covered(space, node))

    def _channel(self, sent: list[Any]) -> Any:
        def send(route: Any, cid: str, action: str, data: Any) -> bool:
            sent.append((route.pin, route.view["authorityDeviceId"], cid, action, list(data)))
            answer = self.answers.get(cid, True)
            if answer is None:
                raise OSError("the channel failed on purpose")
            return bool(answer)

        return send

    def entry(self, template: Any, cid: str, **changes: Any) -> Any:
        self.serial += 1
        at = self.created.created_at_ms + self.random.randint(1, 5000)
        return replace(template, conversation_id=cid, entry_id=f"x-{self.serial:04}", created_at_ms=at, **changes)

    def write(self, cid: str, *entries: Any) -> None:
        lines = {entry.entry_id: entry.to_line().rstrip() for entry in entries}
        update_blocks(self.fs, self.share.space_id, cid, lambda values: values.update(lines))

    def group(self) -> str:
        usable = [cid for cid in self.groups if cid not in self.failing and not self.pending(cid)]
        return self.random.choice(usable) if usable else self.new_group()

    def doc_id(self, cid: str, space: str | None = None) -> str:
        return self.fs.stat(space or self.share.space_id, block_path(cid)).doc_id

    def copied(self, cid: str) -> bool:
        return any(node.name == block_path(cid).rpartition("/")[2] for node in self.fs.listdir(self.other, "conversations"))

    def pending(self, cid: str) -> bool:
        return self.doc_id(cid) in self.waiting or (self.copied(cid) and self.doc_id(cid, self.other) in self.waiting)

    def home(self) -> None:
        self.homes = () if self.homes else (self.other,)

    def copy(self) -> None:
        cid = self.group()
        text, _version = self.fs.read_text(self.share.space_id, block_path(cid))
        if self.copied(cid):
            update_blocks(self.fs, self.other, cid, lambda values: values.update(json.loads(text)))
        else:
            self.fs.write_text(self.other, block_path(cid), text, blocks=True, create_only=True)

    def new_group(self) -> str:
        cid = mint_group_id()
        self.write(cid, replace(self.created, conversation_id=cid))
        self.groups.append(cid)
        return cid

    def message(self) -> None:
        cid = self.group()
        self.write(cid, *(self.entry(self.spoken, cid) for _ in range(self.random.randint(1, 3))))

    def seat(self) -> None:
        cid, route = self.group(), self.random.choice(self.routes or [self.base_route])
        event = replace(self.joined.system, scope=seats.scope(route), seat=seats.binding(route))
        self.write(cid, self.entry(self.joined, cid, system=event))

    def leave(self) -> None:
        cid = self.group()
        self.write(cid, self.entry(self.joined, cid, system=SystemEvent(EVENT_MEMBER_REMOVED, GUEST)))

    def join_without_a_seat(self) -> None:
        cid = self.group()
        event = SystemEvent(EVENT_MEMBER_ADDED, GUEST, self.joined.system.member)
        self.write(cid, self.entry(self.joined, cid, system=event))

    def _keys(self, cid: str) -> list[str]:
        return [row.entry_id for row in self.log.read_status(cid).entries][1:]

    def delete_block(self) -> None:
        cid = self.group()
        keys = self._keys(cid)
        if keys:
            key = self.random.choice(keys)
            update_blocks(self.fs, self.share.space_id, cid, lambda values: values.pop(key, None) and None)

    def member_result(self) -> None:
        cid = self.group()
        self.serial += 1
        key, line = f"{RESULT_PREFIX}x-{self.serial:04}", json.dumps({"outcome": "unchanged", "target": str(self.serial)})
        update_blocks(self.fs, self.share.space_id, cid, lambda values: values.update({key: line}))

    def edit(self) -> None:
        cid = self.group()
        rows = [row for row in self.log.read_status(cid).entries if not row.system]
        if rows:
            row = self.random.choice(rows)
            line = BlockEdit(row.entry_id, row.sender, f"edited {self.serial}", row.created_at_ms + self.serial).to_wire()
            update_blocks(self.fs, self.share.space_id, cid,
                          lambda values: values.update({EDIT_KEY_PREFIX + row.entry_id: line}))

    def child(self) -> None:
        root = self.group()
        state = self.log.read_status(root).state
        if state.created_by:
            self.log.associate(mint_group_id(), root, "side", state.created_by, state.created_at_ms)

    def move(self) -> None:
        if self.aside and self.random.random() < 0.6:
            cid = self.aside.pop()
            self.fs.move(self.share.space_id, f"{cid}.aside", block_path(cid))
            self.groups.append(cid)
            return
        cid = self.group()
        self.fs.move(self.share.space_id, block_path(cid), f"{cid}.aside")
        self.groups.remove(cid)
        self.aside.append(cid)

    def remove(self) -> None:
        if self.removed and self.random.random() < 0.6:
            cid, node_id = self.removed.pop()
            self.fs.restore(self.share.space_id, f"id:{node_id}")
            self.groups.append(cid)
            return
        cid = self.group()
        node_id = self.fs.stat(self.share.space_id, block_path(cid)).node_id
        self.fs.remove(self.share.space_id, block_path(cid))
        self.groups.remove(cid)
        self.removed.append((cid, node_id))

    def text(self) -> None:
        if self.texts and self.random.random() < 0.5:
            cid = self.texts.pop(self.random.randrange(len(self.texts)))
            self.fs.remove(self.share.space_id, block_path(cid), permanent=self.random.random() < 0.5)
            return
        cid = mint_group_id()
        rows = (self.created, self.joined, self.spoken)
        values = {row.entry_id: replace(row, conversation_id=cid).to_line().rstrip() for row in rows}
        self.fs.write_text(self.share.space_id, block_path(cid), json.dumps(values), blocks=False)
        self.texts.append(cid)

    def rename(self) -> None:
        if self.renamed and self.random.random() < 0.6:
            cid, other = self.renamed.pop()
            self.fs.move(self.share.space_id, block_path(other), block_path(cid))
            self.groups.append(cid)
            return
        cid, other = self.group(), mint_group_id()
        self.fs.move(self.share.space_id, block_path(cid), block_path(other))
        self.groups.remove(cid)
        self.renamed.append((cid, other))

    def parent(self) -> None:
        source, target = ("conversations", "aside") if not self.parent_aside else ("aside", "conversations")
        self.fs.move(self.share.space_id, source, target)
        self.parent_aside = not self.parent_aside

    def conflict(self) -> None:
        cid = self.group()
        seated = [row for row in self.log.read_status(cid).entries if row.system and row.system.seat]
        if not seated:
            return
        row = self.random.choice(seated)
        earlier = replace(row, created_at_ms=row.created_at_ms - 10, system=replace(row.system, scope=None, seat=None))
        line = {row.entry_id: earlier.to_line().rstrip()}
        if self.copied(cid):
            update_blocks(self.fs, self.other, cid, lambda values: values.update(line))
        else:
            self.fs.write_text(self.other, block_path(cid), json.dumps(line), blocks=True, create_only=True)

    def metadata(self) -> None:
        self.serial += 1
        self.fs.update_space_meta(self.share.space_id, {"note": str(self.serial)})

    def new_generation(self) -> None:
        space = self.share.space_id
        with self.fs._space_lock(space):
            self.fs._require_rebuild(self.fs._space(space), self.fs._registry(space))
            self.fs._deliver_changes(space)

    def new_instance(self) -> None:
        doc_id = self.doc_id(self.group())
        with self.fs._space_lock(self.share.space_id):
            self.fs._registry(self.share.space_id).export_and_swap(doc_id)

    def failed_read(self) -> None:
        if self.failing:
            self.failing.clear()
            return
        cid = self.group()
        self.write(cid, self.entry(self.spoken, cid))
        self.failing.add(cid)

    def content(self) -> None:
        if self.waiting:
            self.waiting.clear()
        else:
            cid = self.group()
            self.waiting.add(self.doc_id(cid, self.other if self.copied(cid) and self.random.random() < 0.7 else None))
        for space in (self.share.space_id, self.other):
            self.serial += 1
            self.fs.update_space_meta(space, {"note": str(self.serial)})
            self.fs._registry(space).snapshots.clear()

    def route(self) -> None:
        base, pick = self.base_route, self.random.randrange(7)
        other = {**base.peer, "deviceId": "node-c", "masterPublic": "k-c", "serverPublic": "s-c"}
        self.routes = [
            [base],
            [replace(base, view={**base.view, "revision": f"{self.random.randrange(3):064}"})],
            [replace(base, view={**base.view, "authorityDeviceId": "node-b"})],
            [replace(base, peer={**base.peer, "owner": "someone"})],
            [replace(base, peer={**base.peer, "addedAt": "9"})],
            [base, replace(base, peer=other), replace(base, view={**base.view, "spaceId": "not-owned"})],
            [],
        ][pick]

    def answer(self) -> None:
        self.answers[self.random.choice(self.groups or [self.share.cid])] = self.random.choice([True, False, None])

    def wait(self) -> None:
        self.share.clock[0] += self.random.choice([1, 5, 19, 21, 61, 301])

    def step(self) -> None:
        if self.parent_aside:
            name = self.random.choice(["parent", "route", "answer", "wait", "wait", "home", "metadata"])
            self.trail.append(name)
            getattr(self, name)()
            return
        name = self.random.choice([
            "text", "rename", "parent", "conflict",
            "message", "message", "message", "seat", "seat", "leave", "join_without_a_seat", "delete_block", "edit",
            "child", "move", "remove", "metadata", "new_generation", "new_instance", "failed_read", "content",
            "home", "copy", "copy", "route", "route", "answer", "wait", "wait", "new_group", *self.extra,
        ])
        self.trail.append(name)
        getattr(self, name)()

    def wake(self) -> None:
        self.new.clear()
        self.old.clear()
        self.share.first.sync()
        self.before.sync()
        assert self.new == self.old, self.trail
        self.kinds.update(row[3] for row in self.new)


@pytest.mark.parametrize(("seed", "extra"), [
    *((seed, ()) for seed in range(24)), *((seed, ("member_result",) * 4) for seed in range(24, 32)),
])
def test_every_wake_sends_what_the_old_share_sent(share: Share, seed: int, extra: tuple[str, ...]) -> None:
    world = World(share, seed, extra)
    for _ in range(STEPS):
        for _ in range(world.random.randint(0, 2)):
            world.step()
        world.wake()
    assert world.kinds["snapshot"], world.trail
    assert share.count("group.share_missed_change") == 0, world.trail


def test_a_resend_needs_no_read(share: Share) -> None:
    world = World(share, 0)
    world.wake()
    world.failing.add(share.cid)
    share.clock[0] += 21
    world.new.clear()
    world.old.clear()
    share.first.sync()
    world.before.sync()
    assert [row[3] for row in world.new] == ["snapshot"] and world.old == []
