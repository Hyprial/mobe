"""An agent keeps its launch facts after its machine or owner name changed (#1665, lookup by id)."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Iterator

import pytest

from mobe.core.app.composition.cells.member_rows import _agent_for_id
from mobe.core.app.composition.domains import AgentSessionDomains
from mobe.core.runtime.agent.desired_state import DesiredStateStore


@contextmanager
def _opened(root: Path, *, owner: str = "alice", machine: str = "mac") -> Iterator[AgentSessionDomains]:
    """The real domains and facade over the home in *root*, as one daemon start opens them."""

    home = root / "home"
    home.mkdir(exist_ok=True)
    domains = AgentSessionDomains(
        database=root / "state" / "agents.sqlite3",
        desired_state=DesiredStateStore(root / "state" / "desired-state.json"),
        owner=owner, node_id=machine, mobe_home=home,
        worker_running=lambda *_args, **_kwargs: False, clock=time.time,
    )
    try:
        yield domains
    finally:
        assert domains.close()


@pytest.mark.parametrize("now", [{"machine": "renamed"}, {"owner": "bob"}], ids=["machine", "owner"])
def test_an_agent_from_before_the_change_is_found_by_id_where_get_refuses_it(tmp_path, now):
    with _opened(tmp_path) as before:
        agent = before.agents.create("worker")
        assert before.agents.get(agent.agent_id) is not None
    with _opened(tmp_path, **now) as after:
        assert [item.agent_id for item in after.agents.list()] == [agent.agent_id]
        assert after.agents.get(agent.agent_id) is None
        found = _agent_for_id(after, agent.agent_id)
        assert found is not None and (found.actor, found.uri) == ("worker", agent.uri)


def test_only_an_exact_known_id_finds_an_agent(tmp_path):
    with _opened(tmp_path) as domains:
        agent = domains.agents.create("worker")
        domains.agents.rename("worker", "Worker-One")
        for name in ("worker", "Worker-One", agent.uri, "a.unknown", ""):
            assert _agent_for_id(domains, name) is None, name
        assert _agent_for_id(SimpleNamespace(), agent.agent_id) is None


def test_a_destroyed_agent_is_found_neither_by_id_nor_in_the_listing(tmp_path):
    with _opened(tmp_path) as domains:
        agent = domains.agents.create("worker")
        domains.agents.destroy("worker")
        assert domains.agents.list() == ()
        assert _agent_for_id(domains, agent.agent_id) is None


def test_the_lookup_lists_nothing(tmp_path, monkeypatch):
    with _opened(tmp_path) as domains:
        agent = domains.agents.create("worker")

        def listed(*_args):
            raise AssertionError("the lookup listed the directory")

        monkeypatch.setattr(domains.agents, "list", listed)
        monkeypatch.setattr(domains.agent, "read_agents", listed)
        assert domains.agents.by_agent_id(agent.agent_id).actor == "worker"
