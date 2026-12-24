"""The one fixture of the cell handoff tests; its parts live in ``support``."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from mobe.core.app.composition.cell_delivery.headless import HeadlessCellDelivery
from mobe.core.app.runtime.cell_results.handoff import handed_member
from tests.daemon.application.transport.channel.support import (
    _close_application_domains as _close_application_domains,
    durable_application,
)
from tests.support.members import bring_member_online

from .support import CELL, ROUTER, TEAM, NobodyOnline, World, row, snapshot


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    app = durable_application(tmp_path, actors=("team", "asker"))
    app._presence = NobodyOnline()
    for member in ("router", "coder", "reviewer"):
        address = bring_member_online(app, "team", f"s-{member}", member=member)
        assert address == f"{TEAM}@{member}"
    built = World(app, tmp_path, snapshot())
    app._cell_delivery = HeadlessCellDelivery(
        lambda worker: CELL if worker == built.agent_address else None,
        lambda _cell_id: built.cell,
        lambda actor: handed_member(app, actor),
    )
    built.restart()
    assert built.inbox.receive(row("m-1", ROUTER)).accepted
    yield built
    built.inbox.close()
