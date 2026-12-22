"""A golden daemon with its cell runtime composed, and counters on the registrar's work.

``checked`` lists the agents the registrar compared or registered, ``listings``
counts the directory listings it made.  A listing counts only on the thread that
is inside a registrar entry point, so other consumers' reads never do.
"""

from __future__ import annotations

from contextlib import contextmanager
import threading
from collections.abc import Iterator
from typing import Any

from mobe.core.app.composition.cells import cell_runtime


class Work:
    def __init__(self, app: Any, runtime: Any, registrar: Any) -> None:
        self.app, self.runtime, self.registrar = app, runtime, registrar
        self.checked: list[str] = []
        self.listings = 0
        self.inside = threading.local()

    def settle(self) -> None:
        """Run every pending cell notification; a pass may write and queue one more."""

        for _ in range(4):
            self.runtime.run_once()

    def take(self) -> tuple[list[str], int]:
        self.settle()
        with self.registrar._lock:
            taken = sorted(self.checked), self.listings
            self.checked, self.listings = [], 0
        return taken


@contextmanager
def watched(app: Any, monkeypatch: Any) -> Iterator[Work]:
    runtime = cell_runtime(app)
    assert runtime is not None
    registrar = app._agent_cell_registrar
    work = Work(app, runtime, registrar)
    work.settle()
    listing = app.agents.list

    def reconcile_one(agent: Any, *args: Any, **kwargs: Any) -> Any:
        work.checked.append(agent.actor)
        return one(agent, *args, **kwargs)

    def listed() -> Any:
        work.listings += getattr(work.inside, "depth", 0) > 0
        return listing()

    def entered(name: str) -> None:
        real = getattr(registrar, name)

        def call(*args: Any, **kwargs: Any) -> Any:
            work.inside.depth = getattr(work.inside, "depth", 0) + 1
            try:
                return real(*args, **kwargs)
            finally:
                work.inside.depth -= 1

        monkeypatch.setattr(registrar, name, call)

    for name in ("_named", "_full", "_reconcile_one", "reconcile"):
        if hasattr(registrar, name):
            entered(name)
    one = registrar._reconcile_one
    monkeypatch.setattr(registrar, "_reconcile_one", reconcile_one)
    monkeypatch.setattr(app.agents, "list", listed)
    assert work.take()[0] in ([], sorted(agent.actor for agent in listing()))
    yield work
