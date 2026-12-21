"""The shared group of these tests."""

from __future__ import annotations

from typing import Any, Iterator

import pytest

from tests.support.golden.app import golden_daemon as golden_daemon

from .support import Share


@pytest.fixture
def share(golden_daemon: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Share]:
    made = Share(golden_daemon, monkeypatch)
    yield made
    made.close()
