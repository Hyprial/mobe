"""Turn named-route sending on for this directory; the off state has its own tests."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _route_send_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MOBE_ROUTE_SEND", "1")
