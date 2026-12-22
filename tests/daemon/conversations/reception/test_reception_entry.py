"""Use the registry's real headless admission and worker identity mapping."""

from dataclasses import replace
from types import SimpleNamespace

from mobe.core.app.application.messaging.inbox_surface.groups.remote.reception import scope
from mobe.core.domain.cells.actor.contracts import CellActorState
from mobe.core.domain.cells.actor.snapshot import CellActorSnapshot
from mobe.kernel import HarnessLaunchSpec, canonical_agent_uri, member_actor_uri
from tests.daemon.conversations.group_sharing.test_admission_authority import service as service
from tests.support.golden.app import golden_daemon as golden_daemon


def test_named_worker_identifies_the_registered_agent_only_for_the_active_entry(service, monkeypatch):
    app = service.boot.app
    agent = app.agents.require("alpha")
    worker = canonical_agent_uri(app.owner, app.node_id, member_actor_uri(agent.actor, "entry"))
    sibling = canonical_agent_uri(app.owner, app.node_id, member_actor_uri(agent.actor, "sibling"))
    snapshot = CellActorSnapshot(
        cell_id=agent.cell_id, epoch="turn", revision=1, effective_revision=1,
        state=CellActorState.ACTIVE, entry_member="entry",
    )
    running = {worker: "session-one", sibling: "session-two"}
    with monkeypatch.context() as patch:
        patch.setattr(app, "_cell_actor_registry", SimpleNamespace(snapshot=lambda key: snapshot), raising=False)
        for name in ("entry", "sibling"):
            app.desired_state.upsert_harness(HarnessLaunchSpec(
                name=agent.actor, harness="pi", member=name, headless=True,
            ))
        patch.setattr(app, "_managed_worker_running", lambda key, **kw: key in running)
        patch.setattr(app, "_worker_session_ref", running.get)
        assert app._harness_consumer_read_keys(agent.actor) == (agent.uri, worker)
        assert app._entry_reply_scope(worker)[:2] == (agent.uri, agent.cell_id)
        assert app._harness_entry_member(agent) == "entry"
        first = scope.online(app, agent.uri)
        assert first
        del running[worker]
        assert not scope.online(app, agent.uri)
        snapshot = replace(snapshot, entry_member="sibling", revision=2, effective_revision=2)
        second = scope.online(app, agent.uri)
        assert second and second != first
        snapshot = replace(snapshot, source_stale=True)
        assert not scope.online(app, agent.uri)
