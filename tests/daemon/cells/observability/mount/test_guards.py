"""Additional B acceptance: external custody, binding fences and bounded mounts.

S9 layer F, 2026-12-09: the SessionActor is deleted.  The external-terminal
test now makes its interactive binding through the AgentActor
(``liveness.bind``); the session registration, its process pid and lease token,
and the session-row and owner-fence checks are retired with the row.  Custody,
the no-secret projection, observer cancel/close and the binding/launcher
invariants are unchanged.
"""

import dataclasses
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cell_observation import CellObservationView
from tests.daemon.cells.observability.mount.test_mount import composed as composed, registered, settle, Process
from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.runtime.harness.actor.contracts import HarnessProjection, _Record
from mobe.kernel import HarnessLaunchSpec


def test_external_terminal_remains_external_and_binding_is_unchanged(composed):
    app, launcher, *_ = composed
    actor = app.agents.create("terminal").uri
    domains = app._agent_session_domains
    domains.liveness.bind(actor, harness="claude", runtime="interactive",
                          session_id="private-session")
    binding = domains.agent.read_binding(actor)
    cell = domains.cells.snapshot(actor)
    assert cell.custody == "external"
    assert cell.binding_revision == binding.revision
    assert "private-session" not in repr(dataclasses.asdict(cell))
    opened = domains.cells.open(actor)
    domains.cells.cancel(opened.observer_id)
    assert domains.cells.observe(actor, observer_id=opened.observer_id).status == "closed"
    domains.cells.close()
    assert domains.agent.read_binding(actor) == binding
    assert launcher.starts == 0


def test_new_binding_cannot_adopt_old_running_source(composed):
    app, launcher, harness, *_rest, spec = composed
    spec = registered(app, spec)
    settle(app, LifecycleOperation.create("create", spec))
    domains = app._agent_session_domains
    old = domains.cells.snapshot(spec.actor)
    entity = domains.agent.read_agent("worker")
    domains.liveness.release(spec.actor)
    new_binding = domains.liveness.bind(spec.actor, harness="pi", runtime="headless")
    assert new_binding.revision != old.binding_revision
    assert harness.projection.read_observation_source("pi:worker", entity.entity_token,
                                                      new_binding.revision) is None
    new = domains.cells.snapshot(spec.actor)
    assert new.diagnostic_incarnation == old.diagnostic_incarnation
    assert new.lifecycle.state == "unknown" and not new.lifecycle.available
    assert domains.cells.observe(spec.actor, epoch=old.lifecycle.epoch,
                                 after_revision=old.lifecycle.revision).resync_required
    assert launcher.starts == 1


def test_bounded_mount_eviction_releases_only_observers():
    entities = {name: SimpleNamespace(uri=f"agent:o:host:{name}", actor=name, entity_token=f"secret-{name}")
                for name in ("a", "b")}
    agents = SimpleNamespace(read_agent=lambda name: entities.get(name.rsplit(":", 1)[-1]),
                             read_binding=lambda _: SimpleNamespace(revision=1, harness="pi", runtime="headless", session_id=None))
    projection = HarnessProjection()
    processes = [Process(), Process()]
    records = {f"pi:{name}": _Record(HarnessLaunchSpec("pi", name, True), process=process,
                observation_entity_token=f"secret-{name}", observation_binding_revision=1)
               for name, process in zip(entities, processes)}
    projection.publish(records, 1)
    cells = CellObservationView(agents, "host", capacity=1)
    cells.attach_harnesses(projection)
    try:
        a = cells.snapshot(entities["a"].uri)
        opened = cells.open(entities["a"].uri)
        cells.snapshot(entities["b"].uri)
        assert projection.lifecycle_observations.reader.observe(a.target, observer_id=opened.observer_id).status == "closed"
        assert len(projection.lifecycle_observations._bindings) == 1
        restored = cells.snapshot(entities["a"].uri)
        assert restored.diagnostic_incarnation == a.diagnostic_incarnation
        assert restored.lifecycle.epoch != a.lifecycle.epoch
        assert all(process.running for process in processes)
    finally:
        cells.close()
        projection.lifecycle_observations.close()


def test_foreign_canonical_uri_does_not_resolve_by_short_name(composed):
    app, *_ = composed
    app.agents.create("worker")
    cells = app._agent_session_domains.cells
    assert cells.snapshot("agent:other:node:worker") is None
    assert cells.snapshot("worker") is None
    with pytest.raises(ValueError, match="capacity"):
        CellObservationView(None, "host", capacity=0)
