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


class _NobodyOnline:
    """Presence must not claim a member that has no terminal."""

    def actor_online(self, _actor: str) -> bool:
        return False

    def online_actors(self) -> tuple[str, ...]:
        return ()

    def online_mailboxes(self) -> tuple[str, ...]:
        return ()


@pytest.fixture
def cells(tmp_path: Path) -> Iterator[Cells]:
    app = durable_application(tmp_path, actors=("team", "other", "asker"))
    app._presence = _NobodyOnline()
    built = Cells(app, tmp_path)
    yield built
    app._inbox.close()
