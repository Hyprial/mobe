"""Fixtures for the main Agent marker (#1518): a registry and its actor facade."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from mobe.core.app.composition.domains import AgentSessionDomains
from mobe.core.app.composition.events import CorrelatedDomainEvents
from mobe.core.app.composition.views import AgentDirectoryFacade
from mobe.identity import AgentActor, AgentRegistry
from tests.support.actor_hosts import new_actor_host


@pytest.fixture
def registry(tmp_path: Path) -> Iterator[AgentRegistry]:
    instance = AgentRegistry(tmp_path / "agents.sqlite3", owner="op", machine="node-1")
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def facade(registry: AgentRegistry):
    events = CorrelatedDomainEvents()
    actor = AgentActor(registry, event_sink=events.publish, actor_host=new_actor_host())
    domains = object.__new__(AgentSessionDomains)
    domains.agent, domains._registry, domains._agent_events = actor, registry, events
    try:
        yield AgentDirectoryFacade(domains), actor
    finally:
        assert actor.drain(3)
        events.close()
