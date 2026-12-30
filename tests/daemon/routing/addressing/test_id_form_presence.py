"""UUID addressing lane A: presence and routes announce the ``a.`` id URI.

With id-form minting on, a registered agent's record stores
``agent:<owner>:<node>:a.<id>``.  Every runtime key the daemon derives for
that agent -- lifecycle route, liveliness token, zenoh inbox endpoint, local
delivery registration, headless pull key, interactive session actor and the
shared actor-status rows -- must be that stored URI, never one composed from
the short name.  Registry minting itself belongs to the identity lane, so
the fixture stands in for it by storing the id URI at record creation.

Decision (S9-A, 2026-12-08): the first-``session.register`` cases (id URI
keying, turn reporting, name URI with the switch off) were deleted with the
method; no request mints an agent from an interactive registration any more.
"""

from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
from dataclasses import replace
from pathlib import Path

import pytest

import mobe.core.domain.cells.kinds.agent.addressing as addressing
from mobe.core.app.composition import (
    AgentIdentityProjectionView,
    CorrelatedDomainEvents,
    HarnessPortClient,
)
from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor
from mobe.core.edge.adapters.transport.transport.keys import KeySpace
from mobe.identity import AgentRegistry
from mobe.kernel import HarnessLaunchSpec, canonical_agent_uri
from tests.daemon.application.composition.composition.test_final_composition_lifecycle import (
    _Inbox,
    _Launcher,
    _Presence,
    _Registration,
    _close_application,
    _isolated_application,
)

OWNER = "owner"
NODE = "node-1"
NAME_URI = f"agent:{OWNER}:{NODE}:worker"


class _KeyedTransport:
    def __init__(self) -> None:
        self.keys: list[tuple[str, str]] = []

    def _record(self, kind: str, key: str) -> _Registration:
        self.keys.append((kind, key))
        return _Registration()

    def declare_liveliness(self, key: str) -> _Registration:
        return self._record("liveliness", key)

    def subscribe(self, key: str, _callback: object) -> _Registration:
        return self._record("subscribe", key)

    def declare_queryable(self, key: str, _handler: object) -> _Registration:
        return self._record("queryable", key)


class _KeyedLocalDelivery:
    def __init__(self) -> None:
        self.actors: list[str] = []

    def register_actor(self, actor: str) -> _Registration:
        self.actors.append(actor)
        return _Registration()


@pytest.fixture
def id_form(monkeypatch):
    """Switch on id-form minting and store the id URI on new local records."""

    monkeypatch.setattr(addressing, "ID_FORM_MINTING", True)

    def minting(original):
        def create(self, agent):
            agent = replace(
                agent,
                uri=addressing.mint_agent_uri(
                    agent.owner, agent.machine,
                    actor=agent.actor, agent_id=agent.agent_id,
                ),
            )
            return original(self, agent)

        return create

    for method in ("_create_record", "prepare_create_record"):
        monkeypatch.setattr(
            AgentRegistry, method, minting(getattr(AgentRegistry, method))
        )


@pytest.fixture
def started(tmp_path: Path, request, id_form):
    app = _isolated_application(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id=NODE,
        owner=OWNER,
        network_isolated=True,
    )
    request.addfinalizer(lambda: _close_application(app))
    events = CorrelatedDomainEvents()
    harness_actor = HarnessRuntimeActor(
        _Launcher(),
        event_sink=events,
        desired_state=app.desired_state,
        agent_identity=AgentIdentityProjectionView(app._agent_session_domains),
    actor_host_fallback=standalone_actor_host_registry, desired_state_io_factory=DesiredStateIoPort, orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process)
    harnesses = HarnessPortClient(harness_actor, events)
    app._harnesses = harnesses
    app._inbox = _Inbox()  # type: ignore[assignment]
    app._presence = _Presence()  # type: ignore[assignment]
    transport = _KeyedTransport()
    delivery = _KeyedLocalDelivery()
    app._start_lifecycle_manager(
        transport=transport,  # type: ignore[arg-type]
        inbox=app._inbox,  # type: ignore[arg-type]
        local_delivery=delivery,  # type: ignore[arg-type]
        harnesses=harnesses,  # type: ignore[arg-type]
    )
    agent = app.agents.create("worker")
    id_uri = canonical_agent_uri(OWNER, NODE, agent.agent_id)
    assert agent.uri == id_uri
    return app, transport, delivery, id_uri


def test_lifecycle_route_registration_keys_on_the_id_uri(
    started, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.support.members.model_binding import bind_launch, configure_cells
    from tests.support.runtime.environment import UNIT_USER_ID

    app, transport, delivery, id_uri = started
    app.user_id = UNIT_USER_ID
    assert configure_cells(app, monkeypatch) is not None
    spec = bind_launch(app, HarnessLaunchSpec("codex", "worker", False))

    lifecycle = app._lifecycle_spec(spec)
    assert lifecycle.actor == lifecycle.route.route_id == id_uri
    app._ipc_lifecycle_start("lifecycle.start", spec.to_json())  # noqa: SLF001

    keys = KeySpace()
    assert delivery.actors == [id_uri]
    assert ("liveliness", keys.actor_liveliness(id_uri)) in transport.keys
    assert ("subscribe", keys.inbox_all(id_uri)) in transport.keys
    assert not any(NAME_URI in KeySpace.decode_identity(part)
                   for _kind, key in transport.keys for part in key.split("/"))
    assert app._routes.owners(id_uri)
    assert app._routes.owners(NAME_URI) == ()


def test_headless_pull_key_is_the_id_uri(started) -> None:
    app, _transport, _delivery, id_uri = started

    assert app._canonical_harness_uri("worker") == id_uri
    assert app._agent_address("worker") == id_uri
    identity = AgentIdentityProjectionView(app._agent_session_domains)
    assert identity.actor_name(id_uri) == "worker"
    assert identity.entity_token(id_uri) == identity.entity_token("worker")
    assert app._agent_address("squire") == f"agent:{OWNER}:{NODE}:squire"


def test_started_runtime_bridge_pulls_headless_work_at_the_id_uri(
    tmp_path: Path, monkeypatch, id_form
) -> None:
    from mobe.core.app.application.wiring import transport as wiring
    from tests.support.runtime.cell_delivery.composition_probe import _probe
    from tests.daemon.progress.test_progress_end_to_end import _CompositionRuntime

    app, _captured, _links = _probe(monkeypatch, tmp_path)
    wired: dict[str, object] = {}

    class _Bridge(_CompositionRuntime):
        def __init__(self, **kwargs: object) -> None:
            wired.update(kwargs)
            super().__init__(**kwargs)

    monkeypatch.setattr(wiring, "DaemonEventBridge", _Bridge)
    try:
        agent = app.agents.create("worker")
        app._start_runtime()
        pull_key = wired["harness_actor_uri"]
        assert callable(pull_key)
        assert pull_key("worker") == agent.uri == canonical_agent_uri(
            "op", "node-1", agent.agent_id
        )
        assert pull_key("squire") == "agent:op:node-1:squire"
    finally:
        app._close()
        app.agents.close()


def test_dormant_wake_matches_work_queued_at_the_id_uri(started) -> None:
    app, _transport, _delivery, id_uri = started
    queued: dict[str, tuple[str, ...]] = {id_uri: ("m-1",)}

    class _Queue:
        def has_pending_work(self, recipient: str) -> bool:
            return bool(queued.get(recipient))

    app._inbox = _Queue()  # type: ignore[assignment]
    agent = app.agents.require("worker")

    assert app._pending_restore_work(agent) is True
    queued.clear()
    assert app._pending_restore_work(agent) is False


def test_worker_liveness_matches_the_id_uri_without_a_snapshot(started) -> None:
    app, _transport, _delivery, id_uri = started

    class _Supervisor:
        def status(self):
            return ({"name": "worker", "runtime": "codex", "running": True},)

    app._harnesses = _Supervisor()  # type: ignore[assignment]

    assert app._managed_worker_running(id_uri) is True
    assert app._managed_worker_running(NAME_URI) is None


def test_interactive_session_actor_is_the_id_uri(started) -> None:
    app, _transport, _delivery, id_uri = started

    assert app._canonical_interactive_actor("worker") == id_uri
    assert app._canonical_interactive_actor(NAME_URI) == id_uri
    assert app._canonical_interactive_actor(id_uri) == id_uri
    assert app._canonical_interactive_actor("visitor") == (
        f"agent:{OWNER}:{NODE}:visitor"
    )
    foreign = f"agent:peer:{NODE}:worker"
    assert app._canonical_interactive_actor(foreign) == foreign


def test_name_form_is_unchanged_with_the_switch_off(
    tmp_path: Path, request, monkeypatch
) -> None:
    monkeypatch.setattr(addressing, "ID_FORM_MINTING", False)
    app = _isolated_application(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id=NODE,
        owner=OWNER,
        network_isolated=True,
    )
    request.addfinalizer(lambda: _close_application(app))
    app.agents.create("worker")

    assert app._canonical_harness_uri("worker") == NAME_URI
    assert app._canonical_interactive_actor("worker") == NAME_URI
