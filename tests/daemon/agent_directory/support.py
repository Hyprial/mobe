"""A real golden daemon with its agent directory revision started and one opted-in subscription."""

from __future__ import annotations

from contextlib import contextmanager
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

from mobe.core.app.application.messaging.subscription import start_agent_directory


def within(seconds: float):
    deadline = time.monotonic() + seconds
    return lambda: time.monotonic() >= deadline


class Frames:
    """Count revision bumps: each one is a frame an immediate reader would receive.

    The hub coalesces frames nobody has read yet, so a drained frame count alone
    cannot tell one change from several; the bump count can.
    """

    def __init__(self, app: Any, subscription: Any) -> None:
        self.app = app
        self.subscription = subscription
        self.seen = app._agent_directory.revision

    def settle(self) -> None:
        assert self.app._agent_directory.flush(), "directory revision did not settle"

    def count(self, quiet: float = 0.3) -> int:
        self.settle()
        frames = 0
        while (frame := self.subscription.next_frame(within(quiet))) is not None:
            if frame.get("result", {}).get("type") == "agents":
                frames += 1
        self.settle()
        revision = self.app._agent_directory.revision
        bumps, self.seen = revision - self.seen, revision
        assert (frames > 0) == (bumps > 0) and frames <= bumps
        return bumps


@contextmanager
def directory(app: Any) -> Iterator[Frames]:
    start_agent_directory(app)
    with app._subscriptions.open(
        document=None, root=None, state=lambda: ("epoch", "serving"), authorize=lambda: None, agents=True,
    ) as subscription:
        assert subscription.next_frame(within(1))["result"]["reason"] == "open"
        frames = Frames(app, subscription)
        frames.settle()
        assert frames.count() == 0
        yield frames


@contextmanager
def chain(rows) -> Iterator[tuple[Any, Any]]:
    """A writer's notice -> a real revision owner -> a real hub -> one opted-in subscription.

    ``rows()`` derives the agent rows from the writer's own state; the yielded
    ``count()`` returns the ``agents`` frames since the last call.
    """

    from mobe.core.app.application.messaging.subscription.hub import SubscriptionHub
    from mobe.core.app.composition.agent_directory import AgentDirectoryRevision

    def read(actors):
        current = rows()
        if actors is None:
            return current
        return {actor: current.get(actor) for actor in actors}

    hub = SubscriptionHub()
    revision = AgentDirectoryRevision(read, hub)
    revision.start()
    try:
        with hub.open(document=None, root=None, state=lambda: ("epoch", "serving"),
                      authorize=lambda: None, agents=True) as subscription:
            assert subscription.next_frame(within(1))["result"]["reason"] == "open"
            frames = Frames(SimpleNamespace(_agent_directory=revision), subscription)
            yield revision.notice, frames.count
    finally:
        assert revision.close()
