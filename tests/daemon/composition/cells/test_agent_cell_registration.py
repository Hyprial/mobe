"""Every local agent gets its ``agent`` cell once the cell runtime composes (S3).

The S3 ``register_agents`` had no production caller, so no agent cell
existed unless an owner hand-wrote its document.  These tests pin the
production wiring: composing ``cell_runtime(app)`` ensures the agent cell of
every agent the runtime's author owns, an agent created afterwards is
registered through the agent directory's ``on_mutation`` port, and none of
it can fail composition, agent creation or messaging, also with OrgFS down.
"""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.composition.cells import cell_runtime, close_cell_runtime
from mobe.core.app.composition.cells.reconcile import AppLocalMemberFacts
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.identity import org_space_name
from mobe.core.domain.cells.kinds.agent import Agent
from tests.support.identity.cell_runtime import AgentDirectoryReads
from tests.daemon.acceptance.acceptance_support import (
    Outage,
    boot_like_services,
    send,
)
from tests.support.golden.app import (
    ALPHA,
    OWNER_TARGET,
    golden_daemon as golden_daemon,
)
from tests.daemon.cells.runtime.cell_runtime_support import uid_for


def _agent(actor: str, owner: str = "alice") -> Agent:
    return Agent(
        uri=f"agent:{owner}:mac:{actor}",
        actor=actor,
        owner=owner,
        machine="mac",
        entity_token=uuid.uuid4().hex,
    )


class _Agents(AgentDirectoryReads):
    """The agent directory port the wiring reads."""

    def __init__(self, *agents: Agent) -> None:
        self.items = list(agents)
        self.listeners: list[Any] = []
        self.failing = False
        self.lock = threading.Lock()

    def list(self) -> tuple[Agent, ...]:
        if self.failing:
            raise RuntimeError("agent projection unavailable")
        return tuple(self.items)

    def get(self, actor: str) -> Agent | None:
        return next((item for item in self.items if actor in (item.actor, item.uri, item.agent_id)), None)

    def on_mutation(self, listener: Any) -> Any:
        with self.lock:
            self.listeners.append(listener)

        def unregister() -> None:
            with self.lock:
                if listener in self.listeners:
                    self.listeners.remove(listener)

        return unregister

    def create(self, agent: Agent) -> None:
        self.items.append(agent)
        self.mutated(agent.actor)

    def mutated(self, *actors: str, changed: bool = True) -> None:
        for listener in tuple(self.listeners):
            listener(actors, changed)


def _app(tmp_path: Path, agents: _Agents) -> Any:
    fs = LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    fs.create_space(org_space_name("group-acme"))
    logged: list[tuple[str, dict[str, Any]]] = []
    runtime = SimpleNamespace(facade=fs)
    return SimpleNamespace(
        state_dir=tmp_path / "state",
        mobe_home=tmp_path / "home",
        owner="alice",
        user_id=uid_for("user:alice"),
        user_issuer="",
        agents=agents,
        _require_orgfs_runtime=lambda: runtime,
        _log=lambda _level, _component, event, **fields: logged.append((event, fields)),
        logged=logged,
    )


def _events(app: Any, name: str) -> list[dict[str, Any]]:
    return [fields for event, fields in app.logged if event == name]


def test_composing_the_runtime_registers_every_owned_agent_cell(tmp_path: Path) -> None:
    mine, other, hosted = _agent("worker"), _agent("reviewer"), _agent("guest", "bob")
    app = _app(tmp_path, _Agents(mine, other, hosted))
    try:
        runtime = cell_runtime(app)
        assert runtime is not None
        for agent in (mine, other):
            cell = runtime.lookup(agent.cell_id)
            assert cell is not None and cell.kind == "agent"
            assert [member.ref for member in cell.members] == [agent.uri]
        assert runtime.lookup(hosted.cell_id) is None
        assert [fields["agent"] for fields in _events(app, "cell.agent_skipped")] == [
            hosted.uri
        ]
    finally:
        close_cell_runtime(app)


def test_an_agent_created_after_composition_is_registered(tmp_path: Path) -> None:
    agents = _Agents(_agent("worker"))
    app = _app(tmp_path, agents)
    try:
        runtime = cell_runtime(app)
        assert runtime is not None
        later = _agent("later")
        agents.create(later)
        assert runtime.lookup(later.cell_id) is not None
        agents.create(_agent("guest", "bob"))
        agents.create(_agent("another"))
        assert len(_events(app, "cell.agent_skipped")) == 1, "skips are logged once"
    finally:
        close_cell_runtime(app)
    assert agents.listeners == [], "close detaches the agent listener"


def test_one_agent_mutation_reads_launch_facts_for_that_agent_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KP-235: the cost of one mutation must not grow with the number of agents.

    The mutation listener runs on the agent actor thread. Reading launch facts
    for every agent on every mutation made each one cost time in proportion to
    the agent count, so a 64-member daemon spent most of each ``agent start``
    in that listener. Calls made by the cell runtime thread are not counted.
    """

    calls: list[tuple[threading.Thread, str]] = []
    original = AppLocalMemberFacts.facts_for

    def counting(self: AppLocalMemberFacts, agent_id: str, member: str) -> Any:
        calls.append((threading.current_thread(), agent_id))
        return original(self, agent_id, member)

    monkeypatch.setattr(AppLocalMemberFacts, "facts_for", counting)
    seen: dict[int, list[str]] = {}
    expected: dict[int, list[str]] = {}
    for size in (4, 32):
        agents = _Agents(*(_agent(f"worker-{index}") for index in range(size)))
        app = _app(tmp_path / f"size-{size}", agents)
        try:
            runtime = cell_runtime(app)
            assert runtime is not None
            assert all(
                runtime.lookup(agent.cell_id) is not None for agent in agents.items
            )
            changed = agents.items[1]
            expected[size] = [changed.agent_id]
            calls.clear()
            agents.mutated(changed.actor)
            seen[size] = [
                agent_id
                for thread, agent_id in calls
                if thread is threading.current_thread()
            ]
        finally:
            close_cell_runtime(app)
    assert seen == expected, {size: len(ids) for size, ids in seen.items()}


def test_a_mutation_that_names_no_agent_still_reconciles_every_agent(
    tmp_path: Path,
) -> None:
    agents = _Agents(_agent("worker"))
    app = _app(tmp_path, agents)
    try:
        runtime = cell_runtime(app)
        assert runtime is not None
        quiet = _agent("quiet")
        agents.items.append(quiet)
        agents.mutated()
        assert runtime.lookup(quiet.cell_id) is not None
    finally:
        close_cell_runtime(app)


def test_a_mutation_naming_an_agent_that_is_gone_changes_nothing(
    tmp_path: Path,
) -> None:
    agents = _Agents(_agent("worker"))
    app = _app(tmp_path, agents)
    try:
        assert cell_runtime(app) is not None
        agents.mutated("deleted-meanwhile")
        assert not _events(app, "cell.agent_registration_failed")
    finally:
        close_cell_runtime(app)


def test_a_failing_agent_directory_never_fails_composition(tmp_path: Path) -> None:
    agents = _Agents(_agent("worker"))
    agents.failing = True
    app = _app(tmp_path, agents)
    try:
        runtime = cell_runtime(app)
        assert runtime is not None
        assert _events(app, "cell.agent_registration_failed")
        agents.failing = False
        agents.create(_agent("later"))
        assert all(runtime.lookup(agent.cell_id) is not None for agent in agents.items)
    finally:
        close_cell_runtime(app)


def test_the_daemon_registers_its_agents_and_new_ones_with_orgfs_down(
    golden_daemon, monkeypatch
) -> None:
    """Agent registration and the bound owner's inbox remain available during the outage."""

    daemon, recorder = boot_like_services(
        golden_daemon(bypass=False, links=False, bound_owner=True), monkeypatch
    )
    app = daemon.app
    send(app, OWNER_TARGET, ALPHA, "compose")
    assert recorder.run_once().failed is False
    runtime = app._cell_runtime
    assert runtime is not None, "the recorder did not compose the cell runtime"
    for agent in app.agents.list():
        cell = runtime.lookup(agent.cell_id)
        assert cell is not None and cell.kind == "agent", agent.actor
    runtime.run_once()
    assert runtime.dirty() == frozenset()

    outage = Outage(daemon, app._require_orgfs_runtime().facade, "fs-raises")
    outage.down()
    created = app.handle("agent.create", {"name": "delta"})
    assert created["agent"]["actor"] == "delta"
    delta = app.agents.get("delta")
    assert delta is not None and runtime.lookup(delta.cell_id) is not None
    assert send(app, ALPHA, OWNER_TARGET, "while-down")["deliveries"][0]["accepted"]
    outage.up()
