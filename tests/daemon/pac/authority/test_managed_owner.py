"""Managed ownership resolves a pinned incarnation without rewriting graph history."""

from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

from copy import copy
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from mobe.core.app.application import DaemonApplication
from mobe.core.domain.pac.actors.coordinator import ActorCoordinator, FileLaunchResolver, RuntimeObservation
from mobe.core.domain.pac.graphs.authority import PacGraphAuthority
from mobe.core.domain.pac.storage.store import PacGraphStore
from mobe.core.domain.pac.workflows.runtime import GraphWorkflowService, WorkflowServiceError
from mobe.error.pac import PacError
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from mobe.core.app.daemon_wiring import daemon_dependencies
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, pin_owner
from tests.support.pac import load_authored_workflow


class Sender:
    def send(self, **kwargs):
        return kwargs["idempotency_key"]


class LocalWorkerPort:
    def __init__(self, app):
        self.app = app
        self.running = {}
        self.refs = {}

    def status(self):
        return tuple({"name": name, "runtime": seen.harness, "running": True} for name, seen in self.running.items())

    def projected_worker_session_refs(self):
        return dict(self.refs)

    def observe(self, name):
        return self.running.get(name, RuntimeObservation(False))

    def start(self, name, launch, *, operation_id, identity_marker):
        agent = self.app.agents.create(name)
        self.app.desired_state.upsert_harness(HarnessLaunchSpec(
            harness=launch.harness, name=name, headless=True, nickname=identity_marker,
        ))
        self.refs[launch.harness, name] = "local-owned-worker-session"
        observed = RuntimeObservation(True, identity_marker, launch.harness, operation_id,
                                      agent_entity_token=agent.entity_token)
        self.running[name] = observed
        return observed

    def stop(self, name, launch, *, operation_id, identity_marker):
        assert self.running[name].identity_marker == identity_marker
        self.running.pop(name)
        return RuntimeObservation(False)


@pytest.fixture(params=["direct", "authority"])
def world(tmp_path, monkeypatch, request):
    home, state = tmp_path / "mobe", tmp_path / "state"
    home.mkdir(mode=0o700)
    state.mkdir(mode=0o700)
    (home / "settings.json").write_text(json.dumps({"version": 1, "owner": "owner-probe"}))
    for key, value in {
        "HOME": str(tmp_path / "os-home"), "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_STATE_HOME": str(tmp_path / "xdg-state"), "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "MOBE_HOME": str(home), "HARNESS_STATE_DIR": str(state),
        "MOBE_OWNER": "owner-probe", "MOBE_NETWORK_ISOLATED": "1",
        "MOBE_ZENOH_LISTEN": "", "MOBE_ZENOH_CONNECT": "",
    }.items():
        monkeypatch.setenv(key, value)
    for key in ("DBUS_SESSION_BUS_ADDRESS", "HARNESS_SOCKET_PATH", "HARNESS_CONFIG",
                "MOBE_WORKER_ACTOR", "MOBE_WORKER_SESSION_REF", "MOBE_MANAGED_WORKER"):
        monkeypatch.delenv(key, raising=False)
    app = DaemonApplication(state_dir=state, socket_path=tmp_path / "daemon.sock",
                            mobe_home=home, node_id="owner-probe-node", owner="owner-probe",
                            **daemon_dependencies())
    runtime = LocalWorkerPort(app)
    app._harnesses = SimpleNamespace(status=runtime.status,
                                     projected_worker_session_refs=runtime.projected_worker_session_refs)
    app._inbox = SimpleNamespace(pending_messages=lambda _actor: ())
    app._presence = SimpleNamespace(online_actors=lambda: ())
    app._restore_done.set()
    from mobe.core.domain.pac.storage.store import default_database_path
    authority = (PacGraphAuthority(default_database_path(state), Sender(), agent_reader=app.agents.current, actor_host_fallback=standalone_actor_host_registry)
                 if request.param == "authority" else None)
    service = GraphWorkflowService(state_dir=state, owner=app.owner, machine=app.node_id,
                                   sender=Sender(), start_thread=authority is not None,
                                   graph_authority=authority, agent_reader=app.agents.current, load_authored=load_authored_workflow)
    app._workflow_service = service
    app._pac_graph_authority = authority
    store = PacGraphStore(service.database)
    try:
        graph = service.start(
            yaml_text=yaml.safe_dump({"version": 2, "name": "managed-owner-probe",
                                     "on_failure": "hold", "nodes": [
                                         {"id": "work", "task": "complete this node"},
                                         {"id": "later", "task": "later", "owner": "user:owner-probe", "after": ["work"]},
                                     ]}),
            sender="user:owner-probe", operation_key="managed-probe",
        )["graphId"]
        coordinator = ActorCoordinator(store, runtime, daemon_epoch="probe-epoch",
                                       resolver=FileLaunchResolver(tmp_path))
        coordinator.reconcile_all()
        if authority is None:
            service._tick()
        else:
            authority.workflow_tick(service.clock())
        row = next(row for row in service.status(run_id=graph)["nodes"] if row["nodeId"] == "work")
        receipt = store.workflow_worker_receipts(graph)[0]
        agent = app.agents.get(receipt["actor_name"])
        assert agent is not None
        assert receipt["agent_entity_token"] == agent.entity_token
        claims = {"actor": agent.uri, "sessionRef": "local-owned-worker-session"}
        assert app._worker_session_ref(agent.uri) == claims["sessionRef"]
        assert app.workflow_caller(claims) == agent.uri
        assert row["state"] == "requested" and row["requestId"]
        yield SimpleNamespace(app=app, service=service, store=store, graph=graph,
                              row=row, receipt=receipt, agent=agent, claims=claims,
                              runtime=runtime, coordinator=coordinator)
    finally:
        store.close()
        assert service.close()
        if authority is not None:
            assert authority.close()
        app._workflow_service = None
        app._pac_graph_authority = None
        app._close()
        app._close_home_lease()


def completion(world, graph=None, request=None, claims=None):
    return world.app.handle("workflow.complete", {
        **(world.claims if claims is None else claims), "graphId": graph or world.graph,
        "nodeId": "work", "requestId": request or world.row["requestId"],
        "reasonRef": "local-probe:completed",
    }, _trusted_message_origin="ipc")


@pytest.mark.parametrize("spelling", ["official", "compiled"])
def test_managed_worker_with_verified_current_identity_can_complete_its_node(world, spelling):
    assert world.receipt["actor_uri"] == world.row["owner"]
    claims = {**world.claims, "actor": world.agent.uri if spelling == "official" else world.row["owner"]}
    assert world.app.workflow_caller(claims) == world.agent.uri
    try:
        result = completion(world, claims=claims)
    except DaemonRequestError as error:
        pytest.fail(f"{error.code}: {error}", pytrace=False)
    assert result["ok"] is True


def test_same_verified_worker_completes_borrowed_official_owner_graph(world):
    graph = world.service.start(
        yaml_text=yaml.safe_dump({"version": 2, "name": "official-owner-control",
                                 "nodes": [{"id": "work", "task": "complete", "owner": world.agent.uri}]}),
        sender="user:owner-probe", operation_key="borrowed-control",
    )["graphId"]
    if world.app._pac_graph_authority is None:
        world.service._tick()
    else:
        world.app._pac_graph_authority.workflow_tick(world.service.clock())
    row = world.service.status(run_id=graph)["nodes"][0]
    result = completion(world, graph, row["requestId"])
    assert result["ok"] is True and result["actingPrincipal"] == world.agent.uri


@pytest.mark.parametrize("claims", [{"sessionRef": "stale-session"}, {"actor": "agent:foreign:other:worker"}])
def test_invalid_session_or_foreign_actor_remains_refused(world, claims):
    with pytest.raises(DaemonRequestError) as denied:
        completion(world, claims={**world.claims, **claims})
    assert denied.value.code == "PAC_PRINCIPAL_UNVERIFIED"


def operation(world, method, *, claims=None):
    params = {**(world.claims if claims is None else claims), "graphId": world.graph,
              "nodeId": "work", "reasonRef": "test:managed-owner"}
    if method == "workflow.fail":
        params["requestId"] = world.row["requestId"]
    elif method == "pac.flag.set":
        params["expectedRequest"] = world.row["requestId"]
    return world.app.handle(method, params, _trusted_message_origin="ipc")


@pytest.mark.parametrize("method", ["pac.flag.set", "pac.flag.reset", "workflow.fail"])
def test_managed_owner_operations_keep_persisted_identity_and_official_event_actor(world, method):
    if method == "pac.flag.reset":
        operation(world, "pac.flag.set")
    before = world.store.workflow_worker_receipts(world.graph)
    roster = world.store.workflow_roster(world.graph)
    outcome = operation(world, method)
    if method == "workflow.fail":
        assert outcome["state"] == "held"
    else:
        assert outcome["ok"] is True
    assert world.store.node(world.graph, "work").owner == world.row["owner"]
    assert world.store.workflow_worker_receipts(world.graph) == before
    assert world.store.workflow_roster(world.graph) == roster
    if method != "workflow.fail":
        event = world.store.flag_events(world.graph)[-1]
        assert event.actor == world.agent.uri
    else:
        receipt = world.store._db.execute("SELECT actor FROM workflow_outcome_receipts WHERE request_id=?",
                                          (world.row["requestId"],)).fetchone()
        assert receipt["actor"] == world.agent.uri


@pytest.mark.parametrize("method", ["workflow.complete", "pac.flag.set", "pac.flag.reset", "workflow.fail"])
@pytest.mark.parametrize("fault", ["missing-token", "missing-receipt", "new-incarnation"])
def test_managed_owner_proof_failures_do_not_become_name_alias_authority(world, method, fault):
    if method == "pac.flag.reset":
        operation(world, "pac.flag.set")
    claims = world.claims
    if fault == "new-incarnation":
        replacement = world.app._agent_session_domains._registry.rotate_secret_authority(world.agent.actor)
        assert world.app.agents.current(world.agent.actor) == replacement
        assert world.app.workflow_caller(claims) == world.agent.uri
    else:
        with world.store.write():
            if fault == "missing-token":
                world.store._db.execute("UPDATE workflow_worker_receipts SET agent_entity_token=NULL WHERE graph_id=?", (world.graph,))
            else:
                world.store._db.execute("DELETE FROM workflow_worker_receipts WHERE graph_id=?", (world.graph,))
    with pytest.raises(DaemonRequestError) as refused:
        if method == "workflow.complete":
            completion(world, claims=claims)
        else:
            operation(world, method, claims=claims)
    assert refused.value.code == ("WORKFLOW_NOT_OWNER" if method == "workflow.fail" else "PAC_FLAG_NOT_OWNER")


@pytest.mark.parametrize("method", ["workflow.complete", "pac.flag.set", "workflow.fail"])
def test_current_registry_read_failure_refuses_managed_owner(world, monkeypatch, method):
    def unavailable(_name):
        raise RuntimeError("isolated durable identity read unavailable")

    monkeypatch.setattr(world.app._agent_session_domains.agent, "read_current_agent", unavailable)
    assert world.app.workflow_caller(world.claims) == world.agent.uri
    with pytest.raises(DaemonRequestError) as refused:
        if method == "workflow.complete":
            completion(world)
        else:
            operation(world, method)
    assert refused.value.code == ("WORKFLOW_NOT_OWNER" if method == "workflow.fail" else "PAC_FLAG_NOT_OWNER")


@pytest.mark.parametrize("fault", [None, "missing-token", "rotate-after-preflight"])
def test_managed_expansion_checks_live_identity_at_preflight_and_commit(world, monkeypatch, fault):
    policy = {"version": 1, "workRoot": str(world.app.mobe_home),
              "limits": {"owners": ["user:owner-probe"]}}
    (world.app.mobe_home / "pac-expansion.json").write_text(json.dumps(policy))
    world.service.admit = world.app._workflow_admit
    if fault is None:
        pin_owner(world.app, monkeypatch, "owner-probe")
    parent = world.app.handle("workflow.start", {
        "yaml": yaml.safe_dump({"version": 2, "name": "managed-expansion", "nodes": [
            {"id": "planner", "role": "plan", "expands": "slot", "task": "plan"},
            {"id": "slot", "kind": "expansion", "task": "child", "after": ["planner"]},
        ]}), "actor": "user:owner-probe", "operationKey": "expansion-owner-probe",
    }, _trusted_message_origin="ipc")["graphId"]
    assert world.store.graph(parent)["created_by"] == (BOUND_TARGET if fault is None else "user:owner-probe")
    world.coordinator.reconcile_all()
    if world.app._pac_graph_authority is None:
        world.service._tick()
    else:
        world.app._pac_graph_authority.workflow_tick(world.service.clock())
    planner = next(node for node in world.service.status(run_id=parent)["nodes"] if node["nodeId"] == "planner")
    receipt = world.store.workflow_worker_receipts(parent)[0]
    agent = world.app.agents.require(receipt["actor_name"])
    claims = {"actor": agent.uri, "sessionRef": "local-owned-worker-session"}
    assert world.app.workflow_caller(claims) == agent.uri
    child = yaml.safe_dump({"version": 2, "nodes": [
        {"id": "child", "task": "child", "owner": "user:owner-probe", "timeout": "30s"},
    ]})
    for caller in (claims, {"actor": "user:owner-probe"}):
        preview = world.app.handle("workflow.expansion.plan", {
            **caller, "graphId": parent, "nodeId": "slot", "yaml": child,
        }, _trusted_message_origin="ipc")
        assert preview["ok"] is True
    roster = world.store.workflow_roster(parent)
    if fault == "missing-token":
        with world.store.write():
            world.store._db.execute("UPDATE workflow_worker_receipts SET agent_entity_token=NULL WHERE graph_id=?", (parent,))
    elif fault == "rotate-after-preflight":
        admit = world.app._workflow_admit

        def rotate_after_preflight(spec, sender):
            admitted = admit(spec, sender)
            world.app._agent_session_domains._registry.rotate_secret_authority(agent.actor)
            return admitted

        monkeypatch.setattr(world.app, "_workflow_admit", rotate_after_preflight)
    params = {**claims, "graphId": parent, "nodeId": "planner", "requestId": planner["requestId"],
              "reasonRef": "test:managed-expansion", "expansion": child}
    if fault is None:
        result = world.app.handle("workflow.complete", params, _trusted_message_origin="ipc")
        assert result["ok"] is True and result["actingPrincipal"] == agent.uri
        assert world.store.node(parent, "planner").flag
        assert world.store.workflow_worker_receipts(parent) == [receipt]
    else:
        with pytest.raises(DaemonRequestError) as refused:
            world.app.handle("workflow.complete", params, _trusted_message_origin="ipc")
        assert refused.value.code == "WORKFLOW_NOT_OWNER"
        assert not world.store.node(parent, "planner").flag
        assert world.store._db.execute("SELECT 1 FROM workflow_expansions WHERE parent_graph_id=?", (parent,)).fetchone() is None
    assert world.store.workflow_roster(parent) == roster


def _managed_request(world):
    request = world.row["requestId"]
    item = next(n for n in world.store.notifications_by_synthetic_event(world.graph) if n.event_id == request)
    assert item.recipient == world.row["owner"] != world.agent.uri
    sender = copy(world.service.sender)
    sender.downstream = Mock(spec=Sender)
    return sender, dict(
        recipient=item.recipient, sender=item.sender, text=item.text, summary="managed work",
        conversation_id=f"pac-{world.graph}", idempotency_key=f"pac-notify:{request}:{item.edge}",
    )


def _delivery(world):
    return world.store._db.execute(
        "SELECT message_id FROM workflow_deliveries WHERE graph_id=? AND request_id=?",
        (world.graph, world.row["requestId"]),
    ).fetchone()[0]


def test_managed_request_delivers_only_to_the_pinned_official_agent(world):
    sender, args = _managed_request(world)
    before = world.store.workflow_worker_receipts(world.graph)
    sender.send(**args)
    sender.downstream.send.assert_called_once()
    sent = sender.downstream.send.call_args.kwargs
    assert sent["recipient"] == world.agent.uri
    assert sent["idempotency_key"] == args["idempotency_key"]
    assert sent["expires_at_ms"] == world.row["deadlineMs"]
    assert world.store.node(world.graph, "work").owner == args["recipient"]
    assert world.store.workflow_worker_receipts(world.graph) == before


@pytest.mark.parametrize("fault", ["missing-token", "new-incarnation", "unavailable"])
def test_managed_request_refuses_missing_or_changed_identity(world, monkeypatch, fault):
    sender, args = _managed_request(world)
    if fault == "missing-token":
        with world.store.write():
            world.store._db.execute(
                "UPDATE workflow_worker_receipts SET agent_entity_token=NULL WHERE graph_id=?",
                (world.graph,),
            )
    elif fault == "new-incarnation":
        world.app._agent_session_domains._registry.rotate_secret_authority(world.agent.actor)
    else:
        monkeypatch.setattr(
            world.app._agent_session_domains.agent, "read_current_agent", Mock(side_effect=OSError)
        )
    with pytest.raises(PacError) as refused:
        sender.send(**args)
    assert refused.value.code == "WORKFLOW_WORKER_RECEIPT_MISMATCH"
    sender.downstream.send.assert_not_called()
    for recipient in (world.agent.uri, None):
        delivery = dict(message_id=_delivery(world), recipient=recipient)
        assert not world.service.record_request_pruned(**delivery)
        with pytest.raises(WorkflowServiceError) as refused:
            world.service.record_harness_outcome(**delivery, failed=True)
        assert refused.value.code == "WORKFLOW_NOT_OWNER"
    assert world.service.status(run_id=world.graph)["state"] == "running"


@pytest.mark.parametrize("pruned", [True, False])
def test_managed_request_matches_native_failure_to_official_recipient_only(world, pruned):
    message = _delivery(world)
    service = world.service
    logical = dict(message_id=message, recipient=world.row["owner"])
    assert not service.record_request_pruned(**logical)
    with pytest.raises(WorkflowServiceError) as refused:
        service.record_harness_outcome(**logical, failed=True)
    assert refused.value.code == "WORKFLOW_NOT_OWNER"
    actual = dict(message_id=message, recipient=world.agent.uri)
    if pruned:
        assert service.record_request_pruned(**actual)
    else:
        assert service.record_harness_outcome(**actual, failed=True)
    status = service.status(run_id=world.graph)
    assert status["state"] == "held"
    work = next(n for n in status["nodes"] if n["nodeId"] == "work")
    assert work["state"] == "failed"
    assert work["reasonRef"] == ("pac:request-expired" if pruned else "harness:HARNESS_TURN_FAILED")

@pytest.mark.parametrize("fault", ["new-incarnation", "unavailable", "unchanged"])
def test_expired_restart_requires_the_worker_that_received_the_task(world, monkeypatch, fault):
    service, store = world.service, world.store
    assert service.record_request_pruned(message_id=_delivery(world), recipient=world.agent.uri)
    assert service.status(run_id=world.graph)["state"] == "held"
    monkeypatch.setattr(service, "clock", lambda: world.row["deadlineMs"] + 1)
    if fault == "new-incarnation":
        world.app._agent_session_domains._registry.rotate_secret_authority(world.agent.actor)
    elif fault == "unavailable":
        monkeypatch.setattr(
            world.app._agent_session_domains.agent, "read_current_agent", Mock(side_effect=OSError)
        )

    def snapshot():
        return {
            table: [tuple(row) for row in store._db.execute(
                f"SELECT * FROM {table} WHERE graph_id=? ORDER BY rowid", (world.graph,),
            ) if table != "journal" or row["type"] != "delivery_changed"]
            for table in ("workflow_graphs", "workflow_nodes", "nodes", "actor_activations", "journal")
        }

    before = snapshot()
    args = dict(graph_id=world.graph, actor_name=world.agent.actor, actor="user:owner-probe")
    if fault == "unchanged":
        assert service.restart_worker(**args)["state"] == "running"
    else:
        with pytest.raises(WorkflowServiceError) as refused:
            service.restart_worker(**args)
        assert refused.value.code == "WORKFLOW_WORKER_RECEIPT_MISMATCH"
        assert snapshot() == before


@pytest.mark.parametrize("observed", [True, False])
@pytest.mark.parametrize("missing", [True, False])
def test_rotated_worker_during_restart_returns_to_hold(world, monkeypatch, observed, missing):
    service, store = world.service, world.store
    assert service.record_request_pruned(message_id=_delivery(world), recipient=world.agent.uri)
    monkeypatch.setattr(service, "clock", lambda: world.row["deadlineMs"] + 1)
    actor = world.agent.actor
    assert service.restart_worker(
        graph_id=world.graph, actor_name=actor, actor="user:owner-probe",
    )["state"] == "running"
    worker = world.row["actorNode"]
    activation = store._db.execute(
        "SELECT * FROM actor_activations WHERE graph_id=? AND node_id=?", (world.graph, worker),
    ).fetchone()
    replacement = world.app._agent_session_domains._registry.rotate_secret_authority(actor)
    changed = RuntimeObservation(
        True, activation["identity_marker"], "codex", activation["operation_id"],
        agent_entity_token=None if missing else replacement.entity_token,
    )
    if observed:
        world.runtime.running[actor] = changed
    else:
        world.runtime.running.pop(actor)
        monkeypatch.setattr(world.runtime, "start", Mock(return_value=changed))
    world.coordinator.reconcile(world.graph, worker)
    world.coordinator.reconcile(world.graph, worker)
    service._tick()
    status = service.status(run_id=world.graph)
    assert status["state"] == "held"
    task = next(n for n in status["nodes"] if n["nodeId"] == "work")
    assert task["state"] == "failed" and task["reasonRef"] == "pac:launch_failed"
    assert task["requestId"] is None
    assert store.workflow_worker_receipt(world.graph, worker) == world.receipt
    events = store._db.execute(
        "SELECT data_json FROM journal WHERE graph_id=? AND type='launch_failed'", (world.graph,),
    ).fetchall()
    assert len(events) == 1
    failure = json.loads(events[0][0])
    assert failure["errorCode"] == "WORKFLOW_WORKER_RECEIPT_MISMATCH"
    assert failure["operationId"] == activation["operation_id"]
