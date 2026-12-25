"""Short waits of the authority, one real holder and the devices that ask it."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import holders
from mobe.core.edge.adapters.storage.replicated_spaces.sync import pull
from mobe.core.edge.adapters.transport.transport import session_recovery

from ..queries.support import Serving
from .support import Asker


@pytest.fixture(autouse=True)
def short_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """The authority cuts at once, long before a search for holders ends by its own limit."""

    monkeypatch.setattr(session_recovery, "ACCEPTED_TRAFFIC_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(session_recovery, "SEAL_SECONDS", 0.05)
    monkeypatch.setattr(holders, "CANDIDATE_QUERY_SECONDS", 30.0, raising=False)


@pytest.fixture
def no_time_to_ask_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first pause is longer than any time a caller has, so one cut uses it up."""

    monkeypatch.setattr(pull, "INTERRUPTED_PAUSE_SECONDS", 3600.0, raising=False)


@pytest.fixture
def pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The pauses before a repeated query, which take no time here."""

    taken: list[float] = []
    monkeypatch.setattr(pull, "time", SimpleNamespace(monotonic=time.monotonic, sleep=taken.append))
    return taken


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
