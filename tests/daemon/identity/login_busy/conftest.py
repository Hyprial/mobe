"""Every test starts without a wait or a stop: pytest reuses the folder of a passed test, so homes can share a path."""

import pytest

from mobe.core.domain.cells.kinds.user.onboarding.credentials import refresh


@pytest.fixture(autouse=True)
def _no_earlier_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(refresh, "_busy_homes", {})
    monkeypatch.setattr(refresh, "_stopping", set())
