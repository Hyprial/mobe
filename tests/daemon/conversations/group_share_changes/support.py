# Decisions (slice #1667, design group-share-incremental §2.3, §6.1):
# - ``Share`` is the pair of ``group_sharing/test_group_peer.py`` over the real
#   facade: the proxy of the group daemon does not have ``DocumentChanges``, so
#   the tests there cover a store without it and the tests here one with it.
# - ``Counts`` counts what the calling thread does inside ``counted`` only,
#   because the share thread's work is what the design limits.  The test bus
#   runs the peer on that thread too; what the peer parses is left out.
# - Long groups are written with ``GroupLog.append`` in one commit; the entries
#   are ordinary messages of the owner.
"""A shared group with a live peer, and counters of the share's work."""

from __future__ import annotations

import hashlib
import threading
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, Iterator

from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange, seats
from mobe.core.domain.messaging.conversations.record.blocks import block_path
from mobe.core.domain.messaging.interface import GroupEntry, GroupLog
from mobe.kernel import mint_group_id
from tests.daemon.conversations.conversation_support import Log
from tests.daemon.conversations.group_messages.group_message_support import send
from tests.daemon.conversations.group_sharing.test_group_peer import _pair
from tests.daemon.conversations.group_sharing.test_remote_members import ADD, _setup
from tests.daemon.orgfs.space_reads.support import SpaceLockProbe, bounded

GUEST = "user:guest"
BODY = b"x" * 100


class Share:
    def __init__(self, golden: Any, patch: Any) -> None:
        self.patch = patch
        self.clock = [1000.0]
        patch.setattr(exchange, "time", SimpleNamespace(monotonic=lambda: self.clock[0]))
        self.boot, self.cid = _setup(golden, patch)
        self.app, self.fs = self.boot.app, self.boot.fs.inner
        self.placement = self.app._conversation_placement
        self.placement._fs = self.fs
        self.index = getattr(self.placement, "group_index", None)
        self.events = Log()
        patch.setattr(self.app, "_log", self.events)
        self.first, self.second, self.guest_route, self.bus = _pair(self.boot, patch)
        self.sent: list[tuple[str, str, Any]] = []
        real = self.first.channel.send

        def record(route: Any, cid: str, action: str, data: Any) -> bool:
            self.sent.append((cid, action, list(data)))
            return real(route, cid, action, data)

        patch.setattr(self.first.channel, "send", record)

    @property
    def route(self) -> Any:
        return seats.routes_for(self.app)[0]

    @property
    def log(self) -> Any:
        return self.first.local()

    @property
    def space_id(self) -> str:
        return self.log._placement.write_space()

    def path(self, cid: str | None = None) -> str:
        return block_path(cid or self.cid)

    def seat(self, cid: str | None = None, key: str = "seat") -> None:
        self.boot.call(ADD, conversationId=cid or self.cid, member="org/support/" + GUEST, idempotencyKey=key)

    def leave(self, cid: str | None = None, key: str = "leave") -> None:
        self.boot.call("conversations.members.remove", conversationId=cid or self.cid, memberId=GUEST,
                       idempotencyKey=key)

    def say(self, text: str, cid: str | None = None) -> str:
        self.boot.advance()
        return send(self.boot, cid or self.cid, text, key=text)["messageId"]

    def fill(self, cid: str, count: int, *, prefix: str = "old") -> None:
        """*count* ordinary messages of the owner in one commit."""

        first = self.log.read_status(cid).entries[0]
        self.log.append(cid, [
            replace(first, entry_id=f"m-{prefix}-{index:05}", created_at_ms=first.created_at_ms + 1 + index,
                    message_class="interaction", kind="message", system=None, body=BODY, summary="old", intent="request",
                    payload_sha256=hashlib.sha256(BODY).hexdigest())
            for index in range(count)
        ])

    def groups(self, count: int) -> list[str]:
        """*count* more groups without a seat, each a copy of the first one's entries."""

        rows = [row for row in self.log.read_status(self.cid).entries if not (row.system and row.system.seat)]
        made = [mint_group_id() for _ in range(count)]
        for cid in made:
            self.log.append(cid, [replace(row, conversation_id=cid) for row in rows])
        return made

    def elsewhere(self, work: Any) -> Any:
        """*work* on another thread, as a writer of the daemon would run it."""

        box = bounded(work, 10.0)
        assert box.done, box.error or "the write waited for the reader"
        return box.value

    def sync(self) -> list[tuple[str, str, Any]]:
        """One wake of the share; what it handed to the channel."""

        self.sent.clear()
        self.first.sync()
        return list(self.sent)

    def expected(self, cid: str | None = None) -> list[str]:
        """The snapshot lines that a full read gives."""

        return exchange._project(self.log.read_status(cid or self.cid), self.route)

    def fields(self, event: str) -> list[dict[str, Any]]:
        return [fields for _level, _component, name, fields in self.events.events if name == event]

    def built(self) -> list[str]:
        return [fields["reason"] for fields in self.fields("group.index_built")]

    def count(self, event: str) -> int:
        return len(self.fields(event))

    def close(self) -> None:
        self.first.close()
        self.second.close()
        self.placement.close()


class Counts:
    def __init__(self, share: Share) -> None:
        self.share = share
        self.reset()
        self._thread: int | None = None
        patch, outer = share.patch, self
        parse, project, accept = GroupEntry.from_line, exchange._project, exchange._snapshot
        since, listdir, text = share.fs.read_blocks_since, share.fs.listdir, share.fs.read_text
        status = GroupLog.read_status
        read = share.index.read if share.index is not None else None

        def here() -> bool:
            return outer._thread == threading.get_ident()

        def parsed(line: str, **options: Any) -> Any:
            outer.parsed += here()
            return parse(line, **options)

        def at_the_peer(*args: Any) -> Any:
            mine, outer._thread = outer._thread, None
            try:
                return accept(*args)
            finally:
                outer._thread = mine

        def projected(record: Any, route: Any) -> Any:
            data = project(record, route)
            outer.projected += len(data or ()) if here() else 0
            return data

        def blocks(*args: Any) -> Any:
            result = since(*args)
            if here():
                outer.reads += 1
                outer.bytes += sum(len(key) + len(value) for key, value in result.blocks.items())
            return result

        def listed(*args: Any, **options: Any) -> Any:
            outer.listings += here()
            return listdir(*args, **options)

        def whole(*args: Any) -> Any:
            result = text(*args)
            outer.bytes += len(result[0]) if here() else 0
            return result

        def visited(*args: Any) -> Any:
            outer.groups += here()
            return read(*args)

        def full(log: Any, cid: str) -> Any:
            outer.groups += here()
            return status(log, cid)

        patch.setattr(GroupEntry, "from_line", staticmethod(parsed))
        patch.setattr(exchange, "_project", projected)
        patch.setattr(exchange, "_snapshot", at_the_peer)
        patch.setattr(share.fs, "read_blocks_since", blocks)
        patch.setattr(share.fs, "listdir", listed)
        patch.setattr(share.fs, "read_text", whole)
        patch.setattr(GroupLog, "read_status", full)
        if read is not None:
            patch.setattr(share.index, "read", visited)
        self._probe = SpaceLockProbe(share.fs, share.space_id)

    def reset(self) -> None:
        self.parsed = self.projected = self.reads = self.bytes = self.listings = self.groups = self.holds = 0

    @contextmanager
    def counted(self) -> Iterator["Counts"]:
        self.reset()
        self._probe.reset()
        self._thread = threading.get_ident()
        try:
            yield self
        finally:
            self._thread = None
            self.holds = self._probe.count(threading.get_ident())


__all__ = ["GUEST", "Counts", "Share"]
