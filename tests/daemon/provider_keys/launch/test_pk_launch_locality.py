"""Only owner-local agents reach the owner-key authority at launch (contract §3.3, §8.2).

An agent belonging to another owner can never
hold a slot of this owner, so its launch keeps the legacy semantics instead of failing
the owner-local resolution. The real ``context.resolve_agent`` is used here.
"""
from __future__ import annotations

import json

import pytest

from mobe.core.edge.adapters.provider.provider_key_management.launch import held_slots, launch_resolver


@pytest.fixture
def real_resolution(harness):
    (harness.home / "settings.json").write_text(
        json.dumps({"providerKeys": {"authority": "owner-keys"}}), encoding="utf-8")
    del harness.app._provider_key_agent_resolver
    harness.app.agents = harness.registry
    return harness


def test_a_foreign_owner_agent_keeps_the_legacy_launch_with_real_resolution(real_resolution):
    harness = real_resolution
    foreign = harness.foreign_agent()
    harness.service.answer = RuntimeError("must not be called")
    assert launch_resolver(harness.app, registry=harness.registry)(foreign.actor) is None
    assert held_slots(harness.app, foreign.actor, registry=harness.registry) is None
    assert harness.service.calls == []
