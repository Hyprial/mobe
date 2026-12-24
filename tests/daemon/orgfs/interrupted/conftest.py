"""Short waits of the authority, one real holder and the devices that ask it."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.sync import pull
from mobe.core.edge.adapters.transport.transport import session_recovery

from ..queries.support import Serving
from .support import Asker


@pytest.fixture(autouse=True)
def short_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_recovery, "SETTLE_SECONDS", 0.05)
    monkeypatch.setattr(session_recovery, "SEAL_SECONDS", 0.05)


@pytest.fixture
def no_time_to_ask_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first pause is longer than any time a caller has, so one cut uses it up."""

    monkeypatch.setattr(pull, "INTERRUPTED_PAUSE_SECONDS", 3600.0, raising=False)


@pytest.fixture
def holder(tmp_path: Path) -> Iterator[Serving]:
    node = Serving(tmp_path / "holder").bind()
    yield node
    node.close()


@pytest.fixture
def asker(tmp_path: Path, holder: Serving) -> Iterator[Callable[..., Asker]]:
    made: list[Asker] = []

    def make(*holders: str) -> Asker:
        made.append(Asker(tmp_path / f"asker-{len(made)}", holder, holders=holders))
        return made[-1]

    yield make
    for node in made:
        node.close()
