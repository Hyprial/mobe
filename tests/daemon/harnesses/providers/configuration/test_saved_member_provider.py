"""Whose saved provider decides the start of a stopped member.

The Agent's own member uses what is saved on the Agent. A member with another name keeps its own provider and model
in its row, so what the Agent holds must not refuse it, and its own unusable provider is refused before anything is
written.
"""

from __future__ import annotations

from typing import Any

import pytest

from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.daemon.harnesses.actors.authority.support import _Process
from tests.daemon.ipc.contracts.agent.inventory.conftest import (
    lifecycle_host as lifecycle_host, managed_lifecycle as managed_lifecycle, pinned_binary as pinned_binary,
)
from tests.daemon.lifecycle.test_unified_agent_start import app as app

OWN, OTHER = "worker", "second"
CLAUDE = ("anthropic", "sonnet")
DEEPSEEK = ("deepseek", None)


@pytest.fixture
def launched(app: Any, pinned_binary: Any, lifecycle_host: Any) -> list[HarnessLaunchSpec]:
    specs: list[HarnessLaunchSpec] = []
    lifecycle_host(lambda spec: specs.append(spec) or _Process())
    return specs


def _stopped(app: Any, member: str, agent: tuple, row: tuple) -> HarnessLaunchSpec:
    app.agents.create("worker", provider=agent[0], model=agent[1], preferred_harness="claude")
    stored = HarnessLaunchSpec("claude", "worker", False, member=member, status="stopped",
                               model_provider=row[0], model=row[1])
    app.desired_state.upsert_harness(stored)
    return stored


def _start(app: Any, member: str) -> Any:
    return app.start_agent({"name": "worker", "member": member})


def test_a_named_member_starts_with_the_provider_it_keeps(app: Any, launched: list) -> None:
    _stopped(app, OTHER, DEEPSEEK, CLAUDE)

    assert _start(app, OTHER)["running"] is True

    assert [(spec.member, spec.model_provider, spec.model) for spec in launched] == [(OTHER, *CLAUDE)]


@pytest.mark.parametrize(("member", "agent", "row"), [
    (OTHER, CLAUDE, DEEPSEEK), (OTHER, DEEPSEEK, (None, None)), (OWN, DEEPSEEK, CLAUDE),
], ids=["named-keeps-deepseek", "named-keeps-nothing", "own-member"])
def test_an_unusable_provider_is_refused_before_anything_is_written(
    app: Any, launched: list, monkeypatch: pytest.MonkeyPatch, member: str, agent: tuple, row: tuple,
) -> None:
    stored = _stopped(app, member, agent, row)
    before = app.agents.require("worker")
    monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda *_a, **_k: pytest.fail("went on to the launch"))

    with pytest.raises(DaemonRequestError) as refused:
        _start(app, member)

    assert refused.value.code == "INTERACTIVE_PROVIDER_UNSUPPORTED"
    assert ("--member second" in str(refused.value)) is (member == OTHER)
    assert app.agents.require("worker") == before and app.desired_state.load().harnesses == (stored,)
    assert not launched
