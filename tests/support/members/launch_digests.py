"""The launch digest of member programs in rigs that run no terminal.

A real member terminal carries the digest it was launched with.  ``LaunchDigests``
keeps that fact for a stand-in launcher, and the ``launch_digests`` fixture
answers ``live_terminal_digest`` from the ``launch_digests`` of the app.
"""

from __future__ import annotations

from typing import Any

import pytest

from mobe.core.app.composition.cells.member_rows.rows import live_member_digest
from mobe.core.app.composition.cells.reconcile import launch_member_name


class LaunchDigests:
    def __init__(self) -> None:
        self._launches: dict[tuple[str, str], tuple[Any, str | None]] = {}

    def record(self, spec: Any, launch: Any) -> None:
        self._launches[(spec.name, spec.member or spec.name)] = (
            spec, None if launch is None else launch.digest,
        )

    def read(self, app: Any, agent_id: str, member: str) -> str | None:
        agent = next((item for item in app.agents.list() if item.agent_id == agent_id), None)
        found = None if agent is None else self._launches.get((agent.actor, member))
        if found is None:
            return None
        spec, policy = found
        return live_member_digest(
            app, agent_id=agent_id, member=launch_member_name(agent, spec), env_ref=None,
            policy_digest=policy, live_spec=spec,
        )


@pytest.fixture(autouse=True)
def launch_digests(monkeypatch: pytest.MonkeyPatch) -> None:
    def read(app: Any, agent_id: str, member: str, *, paired: bool = False) -> str | None:
        known = getattr(app, "launch_digests", None)
        return None if known is None else known.read(app, agent_id, member)

    monkeypatch.setattr("mobe.core.app.terminals.members.live_terminal_digest", read)
