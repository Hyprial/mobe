# Decisions (slice #1667, design group-share-incremental §6.1 "对照测试"):
# - ``sync`` and ``_sync_group`` are the code before the slice, copied as they
#   were, except that the view pruning is left out: it concerns what a device
#   received, not what it sends.
# - The projection and the full read of ``GroupLog`` are the product's own.  The
#   slice did not change them, and both sides must use the same ones.
"""The group share as it was before the shared index: every wake reads every group."""

from __future__ import annotations

import hashlib
import threading
from typing import Any

from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange, seats
from mobe.core.app.application.messaging.inbox_surface.groups.remote.channel import FAILURES
from mobe.core.app.application.messaging.inbox_surface.groups.remote.exchange import _project


class OldShare:
    def __init__(self, app: Any, local: Any, channel: Any) -> None:
        self.app = app
        self.local = local
        self.channel = channel
        self.stop = threading.Event()
        self.sent: dict[Any, Any] = {}

    def _delayed(self, reason: str) -> None:
        self.app._log("warn", "conversations", "group.sync_delayed", errorType=reason)

    def sync(self):
        log = self.local()
        groups = []
        for cid in log.groups():
            if self.stop.is_set():
                return
            try:
                read = log.read_status(cid)
                if any(row.system and row.system.seat for row in read.entries):
                    groups.append((cid, read))
            except FAILURES as error:
                self._delayed(type(error).__name__)
        if not groups:
            return
        active = set()
        for route in seats.routes_for(self.app):
            if self.stop.is_set():
                return
            try:
                pin = route.pin
                active.add(pin)
                if not seats.owns(self.app, route, self.app.owner):
                    continue
            except FAILURES as error:
                self._delayed(type(error).__name__)
                continue
            for cid, read in groups:
                if self.stop.is_set():
                    return
                try:
                    self._sync_group(route, pin, cid, read)
                except FAILURES as error:
                    self._delayed(type(error).__name__)
        self.sent = {key: data for key, data in self.sent.items() if key[1] in active}

    def _sync_group(self, route, pin, cid, read):
        key = (cid, pin)
        data = _project(read, route)
        if not data:
            if key in self.sent and not read.pending:
                if self.channel.send(route, cid, "withdraw", []):
                    del self.sent[key]
                else:
                    self._delayed("WithdrawUnconfirmed")
            return
        signature = hashlib.sha256("".join(data).encode()).digest()
        previous, stamp = self.sent.get(key, (None, 0))
        if previous == signature and exchange.time.monotonic() - stamp < 20:
            return
        if self.channel.send(route, cid, "snapshot", data):
            self.sent[key] = signature, exchange.time.monotonic()
        else:
            self._delayed("SnapshotUnconfirmed")
