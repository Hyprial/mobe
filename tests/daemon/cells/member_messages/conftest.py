"""The one fixture of the member message tests; its parts live in ``support``."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.daemon.application.transport.channel.support import (
    _close_application_domains as _close_application_domains,
    durable_application,
)

from .support import Cells


@pytest.fixture
def cells(tmp_path: Path) -> Iterator[Cells]:
    app = durable_application(tmp_path, actors=("team", "asker"))
    built = Cells(app, tmp_path)
    yield built
    app._inbox.close()
