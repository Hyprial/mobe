"""The launch digest of member programs in rigs that run no terminal.

A real member terminal carries the digest it was launched with.  ``LaunchDigests``
keeps that fact for a stand-in launcher, and the ``launch_digests`` fixture
answers ``live_terminal_digest`` from the ``launch_digests`` of the app.

A restart of a terminal member waits until its turns are known to be over.
A rig without a terminal connector has nobody to say so, so the fixture
answers that no turn is open.  That a restart does wait for an open turn is
checked with the real connector, which this fixture leaves alone, by
``tests/daemon/cells/reconcile/startup/test_interactive_turn_drain.py``.
"""

from __future__ import annotations

from typing import Any

import pytest

from mobe.core.app.composition.cells.member_rows.rows import live_member_digest
from mobe.core.app.composition.cells.reconcile import AppLocalMemberFacts, launch_member_name
from mobe.core.domain.cells.ports import MemberTurnSet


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
    turns_for = AppLocalMemberFacts.turns_for

    def turns(facts: Any, spec: Any) -> MemberTurnSet | None:
        found = turns_for(facts, spec)
        if found is None or getattr(facts._app, "_member_terminal_connector", None) is not None:
            return found
        return MemberTurnSet(complete=True)

    monkeypatch.setattr(AppLocalMemberFacts, "turns_for", turns)
