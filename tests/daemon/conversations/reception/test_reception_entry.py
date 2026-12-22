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


def test_only_current_named_entry_reads_its_preapproval_from_the_supervised_batch(service, monkeypatch):
    from uuid import uuid4

    from mobe.core.app.application.messaging.inbox_surface.groups.remote import authority
    from mobe.core.domain.messaging.inbox.contracts.origin import OriginClaimant

    app = service.boot.app
    agent = app.agents.require("alpha")
    worker = canonical_agent_uri(app.owner, app.node_id, member_actor_uri(agent.actor, "entry"))
    sibling = canonical_agent_uri(app.owner, app.node_id, member_actor_uri(agent.actor, "sibling"))
    snapshot = CellActorSnapshot(
        cell_id=agent.cell_id, epoch="turn", revision=1, effective_revision=1,
        state=CellActorState.ACTIVE, entry_member="entry",
    )
    sessions = {worker: "session-one", sibling: "session-two"}
    for name in ("entry", "sibling"):
        app.desired_state.upsert_harness(HarnessLaunchSpec(name=agent.actor, harness="pi", member=name, headless=True))
    with monkeypatch.context() as patch:
        patch.setattr(app, "_worker_session_ref", sessions.get)
        patch.setattr(app, "_cell_actor_registry", SimpleNamespace(snapshot=lambda key: snapshot), raising=False)

        def reserve(recipient):
            message = authority._message(service.root, "release", uuid4().hex, "user:guest", recipient,
                                         "other", authority._now())
            app._inbox.receive(message)
            app._inbox.claim_origin(recipient, (message.message_id,), OriginClaimant.headless(agent.uri))
            assert app._inbox.read_origin_claims()[message.message_id].owner_actor == agent.uri
            return message.message_id

        def read(actor):
            batch = app.handle("message.pending.batch", {"actor": actor, "sessionRef": sessions[actor]})
            return [item["messageId"] for item in batch["items"]]

        original = reserve(worker)
        unrelated = reserve(agent.uri)
        assert read(sibling) == []
        snapshot = replace(snapshot, entry_member="sibling", revision=2, effective_revision=2)
        assert read(worker) == []
        assert read(sibling) == []
        assert not app._inbox.has_fetched(original)
        snapshot = replace(snapshot, entry_member="entry", revision=3, effective_revision=3)
        assert read(worker) == [original]
        assert app._inbox.has_fetched(original) and not app._inbox.has_fetched(unrelated)
        assert app._inbox.read_origin_claims()[original].owner_actor == agent.uri
