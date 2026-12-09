from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _initialized_command_home(tmp_path: Path) -> None:
    (tmp_path / "home").mkdir(mode=0o700)
