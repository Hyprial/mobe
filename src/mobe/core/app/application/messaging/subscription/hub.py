"""Bounded, process-local change signals shared by daemon stream transports."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

from mobe.kernel import ipc_errors

CAPACITY = 32
HEARTBEAT_SECONDS = 15.0
EXPIRY_SECONDS = 1800.0
_CANCEL_INTERVAL = 0.1
_AUTH_INTERVAL = 0.5


class SubscriptionHub:
    def __init__(self, *, capacity: int = CAPACITY) -> None:
        self._capacity = capacity
        self._changed = threading.Condition()
        self._active: set[Subscription] = set()
        self._sealed = False

    @contextmanager
    def open(
        self, *, document: str | None, root: str | None, state: Callable[[], tuple[str, str]],
        authorize: Callable[[], None], authorize_document: Callable[[], None] | None = None,
        direct: frozenset[str] | None = None,
    ) -> Iterator[Subscription]:
        with self._changed:
            if self._sealed or len(self._active) >= self._capacity:
                raise ipc_errors.DaemonUnavailableError("Subscription capacity unavailable")
            subscription = Subscription(self, document, root, state, authorize, authorize_document, direct)
            self._active.add(subscription)
        try:
            authorize()
            if authorize_document is not None:
                authorize_document()
            yield subscription
        finally:
            with self._changed:
                self._active.discard(subscription)
                subscription._closed = True
                self._changed.notify_all()

    def history(
        self, document: str, *, reset: bool = False, membership: bool = False, direct: frozenset[str] | None = None,
    ) -> None:
        with self._changed:
            for subscription in self._active:
                if direct is not None and subscription.direct == direct:
                    subscription._reset = "resync"
                if subscription.document == document:
                    subscription._dirty = True
                    if reset:
                        subscription._reset = "resync"
                if membership and document in (subscription.root, subscription.document):
                    subscription._permission_revision += 1
                    if subscription.document != document:
                        subscription._reset = "resync"
            self._changed.notify_all()

    def catalog_changed(self) -> None:
        with self._changed:
            self._changed.notify_all()

    def seal(self) -> None:
        with self._changed:
            self._sealed = True
            self._changed.notify_all()


class Subscription:
    def __init__(
        self, hub: SubscriptionHub, document: str | None, root: str | None,
        state: Callable[[], tuple[str, str]], authorize: Callable[[], None],
        authorize_document: Callable[[], None] | None, direct: frozenset[str] | None,
    ) -> None:
        self.document = document
        self.direct = direct
        self.root = root
        self._hub = hub
        self._state = state
        self._opened_state = state()
        self._authorize = authorize
        self._authorize_document = authorize_document
        self._closed = False
        self._dirty = False
        self._reset: str | None = None
        self._permission_revision = 0
        self._checked_revision = 0
        self._seq = 0
        self._nonce = uuid4().hex
        self._terminal = False
        now = time.monotonic()
        self._expiry = now + EXPIRY_SECONDS
        self._heartbeat = now + HEARTBEAT_SECONDS
        self._next_auth = now

    def should_abort_write(self) -> bool:
        with self._hub._changed:
            return (self._closed or self._hub._sealed
                    or self._permission_revision != self._checked_revision)

    def next_frame(self, cancelled: Callable[[], bool]) -> dict[str, Any] | None:
        changed = self._hub._changed
        while not cancelled():
            now = time.monotonic()
            with changed:
                if self._closed or self._terminal or self._hub._sealed:
                    return None
                state = self._state()
                catalog = self._seq > 0 and state != self._opened_state
                event_due = (self._seq == 0 or catalog or self._reset is not None or self._dirty
                             or now >= self._expiry)
                due = event_due or now >= self._heartbeat
                revision = self._permission_revision
                if not due and now < self._next_auth:
                    changed.wait(min(_CANCEL_INTERVAL, self._next_auth - now))
                    continue
            try:
                self._authorize()
                if event_due and self._authorize_document is not None:
                    self._authorize_document()
            except Exception:
                with changed:
                    self._closed = True
                if self._seq == 0:
                    raise
                return None
            self._next_auth = now + _AUTH_INTERVAL
            if not due:
                continue
            if cancelled():
                return None
            with changed:
                if self._closed or self._hub._sealed:
                    return None
                if revision != self._permission_revision or state != self._state():
                    continue
                self._checked_revision = revision
                self._heartbeat = now + HEARTBEAT_SECONDS
                if not event_due:
                    return {"heartbeat": True}
                return self._frame(now, state, catalog)
        return None

    def _frame(self, now: float, state: tuple[str, str], catalog: bool) -> dict[str, Any]:
        if self._seq == 0:
            self._opened_state = state
            event: dict[str, Any] = {"type": "reset", "reason": "open"}
        elif catalog:
            self._terminal = True
            event = {"type": "catalog"}
        elif now >= self._expiry:
            self._terminal = True
            event = {"type": "reset", "reason": "expiry"}
        elif self._reset is not None:
            event = {"type": "reset", "reason": self._reset}
            self._reset = None
            self._dirty = False
        elif self._dirty:
            event = {"type": "history", "conversationId": self.document,
                     "version": f"{self._nonce}.{self._seq + 1}"}
            self._dirty = False
        else:
            return {"heartbeat": True}
        self._seq += 1
        epoch, phase = state
        return {"result": {**event, "seq": self._seq, "epoch": epoch, "phase": phase}}
