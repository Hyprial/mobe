"""One subscription that asked for ``groups`` frames on a daemon whose group documents are real."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import time
from typing import Any

from mobe.core.app.application.messaging.subscription import _SubscriptionMixin, close_agent_directory, start_agent_directory


def within(seconds: float):
    deadline = time.monotonic() + seconds
    return lambda: time.monotonic() >= deadline


def kinds(subscription: Any, quiet: float = 0.3) -> list[str]:
    seen = []
    while (frame := subscription.next_frame(within(quiet))) is not None:
        seen.append(frame["result"]["type"])
    return seen


class Watch:
    """Counts changes of the group list, not only the frames, because the hub coalesces unread frames."""

    def __init__(self, app: Any, subscription: Any) -> None:
        self.app, self.subscription = app, subscription
        self.seen = app._group_list.revision

    def arrives(self) -> int:
        """Waits for a frame nobody announced, then counts like ``count``."""
        frame = self.subscription.next_frame(within(10))
        assert frame is not None
        return self.count([frame["result"]["type"]])

    def count(self, taken: list[str] | None = None) -> int:
        assert self.app._group_list.flush()
        frames = [*(taken or ()), *kinds(self.subscription)]
        assert self.app._group_list.flush()
        bumps, self.seen = self.app._group_list.revision - self.seen, self.app._group_list.revision
        assert set(frames) <= {"groups"} and (len(frames) > 0) == (bumps > 0) and len(frames) <= bumps
        return bumps


@contextmanager
def watched(app: Any, owner: str) -> Iterator[Watch]:
    start_agent_directory(app)
    try:
        with _SubscriptionMixin.open_subscription(
            app, {"from": owner, "groups": True}, authorize=lambda: True, agent_list=True,
        ) as subscription:
            assert subscription.next_frame(within(5))["result"]["reason"] == "open"
            yield Watch(app, subscription)
    finally:
        close_agent_directory(app, timeout=5)
