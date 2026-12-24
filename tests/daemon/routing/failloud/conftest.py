"""Shared fixtures for the UUID-addressing fail-loud tests (spec §2.3)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.domain.cells.kinds.agent import addressing
from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    LocalFirstDeliveryTransport,
    MemoryDeliveryTransport,
)
from mobe.kernel import canonical_agent_uri
from tests.kernel.actors.identity.support import _registered, application
from tests.support.actor_hosts import new_actor_host
from tests.support.runtime._owned_applications import close_application

OWNER = "op"
NODE = "node-1"


def name_uri(name: str) -> str:
    return canonical_agent_uri(OWNER, NODE, name)


def send(app: DaemonApplication, target: str) -> dict:
    return app.handle(
        "message.send",
        {
            "from": _registered(app, "driver"),
            "to": [target],
            "summary": "hi",
            "message": "hi",
        },
    )


@pytest.fixture
def id_form(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(addressing, "ID_FORM_MINTING", True)


def _populated(tmp_path: Path) -> Iterator[DaemonApplication]:
    instance = application(tmp_path)
    try:
        _registered(instance, "driver")
        instance.handle("agent.create", {"name": "worker"})
        yield instance
    finally:
        close_application(instance)


@pytest.fixture
def app(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[DaemonApplication]:
    """Switch off: name-minted records, the pre-flip behaviour."""

    monkeypatch.setattr(addressing, "ID_FORM_MINTING", False)
    yield from _populated(tmp_path)


@pytest.fixture
def flipped(id_form: None, tmp_path: Path) -> Iterator[DaemonApplication]:
    """Switch on before any record exists, so records are id-minted."""

    yield from _populated(tmp_path)


@pytest.fixture
def owned_inbox(flipped, tmp_path, monkeypatch):
    """The production inbox facade, which answers a replayed send."""

    claim = flipped._local_recipient_claimed
    delivery = LocalFirstDeliveryTransport(
        MemoryDeliveryTransport(), origin_node=NODE, local_node_id=NODE,
        local_owner=OWNER, recipient_claimed=claim,
    )
    database = tmp_path / "owned" / "inbox.sqlite3"
    coordinator = DeliveryCustodyCoordinator(
        database, delivery, SimpleNamespace(publish=lambda _event: None),
        node_id=NODE, service_options={"recipient_claimed": claim}, actor_host=new_actor_host(),
    )
    inbox = DeliveryCustodyFacade(coordinator, database)
    delivery.bind_receiver(inbox.receive)
    with monkeypatch.context() as patch:
        patch.setattr(flipped, "_inbox", inbox)
        try:
            yield inbox
        finally:
            inbox.close()
