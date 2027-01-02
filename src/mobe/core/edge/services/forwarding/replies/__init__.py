"""Dispatch decoded sidecar replies to the request that owns each reply."""

from __future__ import annotations

import queue
import threading
from dataclasses import dataclass, field
from typing import Any, Literal


UntaggedMode = Literal["none", "error", "any", "all"]


@dataclass
class ReplyWaiter:
    request_id: str | None
    untagged: UntaggedMode
    mailbox: queue.Queue[Any] = field(default_factory=queue.Queue)


class ReplyDispatcher:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiters: dict[str, ReplyWaiter] = {}
        self._untagged_waiter: ReplyWaiter | None = None
        self._fatal: BaseException | None = None

    @property
    def fatal(self) -> BaseException | None:
        with self._lock:
            return self._fatal

    def register(
        self, request_id: str | None, *, untagged: UntaggedMode = "none"
    ) -> ReplyWaiter:
        waiter = ReplyWaiter(request_id, untagged)
        with self._lock:
            if untagged != "none" and self._untagged_waiter is not None:
                raise RuntimeError("only one untagged reply waiter is allowed")
            if request_id is not None and request_id in self._waiters:
                raise RuntimeError(f"reply waiter already exists for {request_id}")
            if untagged != "none":
                self._untagged_waiter = waiter
            if request_id is not None:
                self._waiters[request_id] = waiter
            if self._fatal is not None:
                waiter.mailbox.put(self._fatal)
        return waiter

    def unregister(self, waiter: ReplyWaiter) -> None:
        with self._lock:
            if self._untagged_waiter is waiter:
                self._untagged_waiter = None
            if waiter.request_id is not None and self._waiters.get(waiter.request_id) is waiter:
                del self._waiters[waiter.request_id]

    def deliver(self, event: dict[str, Any]) -> None:
        with self._lock:
            if self._fatal is not None:
                return
            request_id = event.get("requestId")
            if request_id is not None:
                if not isinstance(request_id, str):
                    return
                waiter = self._waiters.get(request_id)
                if waiter is not None:
                    waiter.mailbox.put(event)
                    return
                waiter = self._untagged_waiter
                if waiter is None or waiter.untagged != "all":
                    return
            else:
                waiter = self._untagged_waiter
                if waiter and waiter.untagged == "any" and event.get("event") in ("membership-changed", "readiness"):
                    return
            if waiter is not None and (
                waiter.untagged in {"any", "all"}
                or (waiter.untagged == "error" and event.get("event") == "error")
            ):
                waiter.mailbox.put(event)

    def fail(self, error: BaseException) -> BaseException:
        with self._lock:
            if self._fatal is None:
                self._fatal = error
                waiters = list(self._waiters.values())
                if self._untagged_waiter is not None and all(
                    waiter is not self._untagged_waiter for waiter in waiters
                ):
                    waiters.append(self._untagged_waiter)
                for waiter in waiters:
                    waiter.mailbox.put(error)
            return self._fatal
