"""G0 goldens for the ``routine.*``, agent and PAC/workflow methods.

These are the control-plane methods phase A touches outside ``message.*``.
The legacy ``session.*`` scenario left with those methods (S9).

``agents`` and ``workflows`` record the daemon without routine or workflow
services. Agent creation succeeds, and workflow requests report
``WORKFLOW_UNAVAILABLE``. ``routines`` ends with a resident agent created
after the final explicitly configured routine has been removed.
``workflows-live`` runs a real ``GraphWorkflowService``: start, list, status, node.inspect, complete, fail,
cancel and the PAC worker's ``message.reply`` to a ``workflow-<uuid>``
dispatch, whose outbox row carries ``reply:workflow-<uuid>``.
The routine service is the real ``RoutineService`` behind its shell adapter
(as the agent-entity suite wires it); PAC graphs live in the real
``PacGraphStore`` of the daemon state directory.
"""

from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

from collections.abc import Callable
from functools import partial

import pytest
import yaml

from mobe.core.domain.pac.routine.execution.service import RoutineService
from mobe.core.app.application import DaemonRequestError
from mobe.core.domain.cells.actor import CellActorRegistry
from mobe.core.app.composition.cells import cell_runtime
from mobe.core.domain.pac.graphs.edits import add_node, create_graph
from mobe.core.domain.pac.storage.store import PacGraphStore, default_database_path
from mobe.core.app.daemon_wiring.routine_service import RoutineServiceAdapter
from tests.daemon.cells.actor.actor_support import wait_until
from tests.support.golden.app import (
    ALPHA,
    BETA,
    GAMMA,
    OWNER_USER,
    SESSIONS,
    GoldenDaemon,
    golden_daemon as golden_daemon,
)
from tests.support.golden.snapshot import Golden
from tests.support.pac import load_authored_routine

GROUP = "control"


class _RoutinePac:
    def rearm_boundary(self, *, routine_name: str) -> int:
        del routine_name
        return 0


def _routine(name: str, actor: str, *, interval: str = "15m") -> str:
    return yaml.safe_dump(
        {
            "version": 2,
            "mode": "scheduled",
            "name": name,
            "schedule": {"interval": interval},
            "task": "golden duty",
            "actor": actor,
            "role": "review",
            "on_task_timeout": {"action": "escalate", "escalate_to": OWNER_USER},
        }
    )


def _workflow(owner: str) -> str:
    return yaml.safe_dump(
        {
            "version": 2,
            "name": "golden-flow",
            "nodes": [{"id": "work", "owner": owner, "task": "work", "role": "review"}],
        }
    )


def _enable_routines(daemon: GoldenDaemon) -> None:
    service = RoutineService(
        pac=_RoutinePac(), alarm=object(), state_dir=daemon.app.state_dir,
        load_authored=load_authored_routine,
    actor_host_fallback=standalone_actor_host_registry)
    daemon.app._routine_service = RoutineServiceAdapter(service)


def scenario_routines(daemon: GoldenDaemon) -> Golden:
    golden = daemon.golden(GROUP, "routines")
    golden.call("routine.list", {"actor": OWNER_USER}, label="unavailable")
    golden.call("routine.add", {"yaml": _routine("golden-duty", ALPHA), "actor": OWNER_USER},
                label="unavailable")
    _enable_routines(daemon)
    golden.call("routine.list", {"actor": OWNER_USER}, label="empty")
    golden.call("routine.add", {"yaml": _routine("golden-duty", ALPHA), "actor": OWNER_USER})
    golden.call("routine.add", {"yaml": _routine("golden-duty", ALPHA), "actor": OWNER_USER},
                label="duplicate")
    golden.call("routine.add", {"yaml": "version: 2\nname: [", "actor": OWNER_USER},
                label="bad-yaml")
    golden.call("routine.list", {"actor": OWNER_USER})
    golden.call("routine.status", {"name": "golden-duty", "actor": OWNER_USER})
    golden.call("routine.set", {"name": "golden-duty", "actor": OWNER_USER,
                                "yaml": _routine("golden-duty", ALPHA, interval="30m")})
    golden.call("routine.pause", {"name": "golden-duty", "actor": OWNER_USER})
    golden.call("routine.resume", {"name": "golden-duty", "actor": OWNER_USER})
    golden.call("routine.status", {"name": "golden-duty", "actor": BETA,
                                   "sessionRef": SESSIONS["beta"]}, label="not-owner")
    golden.call("routine.status", {"name": "missing", "actor": OWNER_USER}, label="missing")
    golden.call("routine.audit", {"actor": OWNER_USER})
    golden.call("routine.remove", {"name": "golden-duty", "actor": OWNER_USER},
                label="last-binding")
    golden.call("routine.list", {"actor": OWNER_USER}, label="after-remove")
    golden.call("agent.create", {"name": "delta"}, label="zero-routines")
    golden.call("routine.list", {"actor": OWNER_USER}, label="after-agent-create")
    golden.call("agent.create", {"name": "delta", "existing": "reuse"},
                label="reuse-unbound")
    golden.call("agent.create", {"name": "delta"}, label="duplicate")
    golden.call("routine.list", {"actor": OWNER_USER}, label="after-reuse")
    return golden


def test_agent_exchanges_messages_after_its_final_routine_is_removed(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    _enable_routines(daemon)
    handle = partial(daemon.app.handle, _trusted_message_origin="ipc")
    handle("routine.add", {"yaml": _routine("duty", ALPHA), "actor": OWNER_USER})
    with pytest.raises(DaemonRequestError) as denied:
        handle("routine.remove", {"name": "duty", "actor": BETA, "sessionRef": SESSIONS["beta"]})
    assert denied.value.code == "CALLER_NOT_AUTHORIZED"
    removed = handle("routine.remove", {"name": "duty", "actor": OWNER_USER})
    assert removed["removed"] is True
    assert handle("routine.list", {"actor": OWNER_USER})["routines"] == []

    sender = {"from": ALPHA, "sessionRef": SESSIONS["alpha"]}
    peer = {"from": BETA, "sessionRef": SESSIONS["beta"]}
    sent = handle("message.send", {
        **sender, "to": [BETA], "summary": "request", "message": "still here",
        "idempotencyKey": "after-final-removal",
    })
    request_id = sent["messageId"]
    assert handle("message.read_body", {**peer, "messageId": request_id})["message"] == "still here"
    reply = handle("message.reply", {**peer, "messageId": request_id, "summary": "reply", "message": "received"})
    assert handle("message.read_body", {**sender, "messageId": reply["replyMessageId"]})["message"] == "received"


def _graph(daemon: GoldenDaemon) -> str:
    store = PacGraphStore(default_database_path(daemon.app.state_dir))
    try:
        graph_id = create_graph(store, name="golden", created_by=ALPHA)["graphId"]
        add_node(
            store,
            daemon.app.state_dir,
            graph_id=graph_id,
            node_id="work",
            owner=ALPHA,
            brief_ref="r#work",
            expect_version=1,
        )
        return str(graph_id)
    finally:
        store.close()


def scenario_workflows(daemon: GoldenDaemon) -> Golden:
    golden = daemon.golden(GROUP, "workflows")
    golden.call("workflow.plan", {"yaml": _workflow(ALPHA), "actor": OWNER_USER})
    golden.call("workflow.plan", {"yaml": _workflow("agent:op:node-1:nobody"),
                                  "actor": OWNER_USER}, label="unknown-owner")
    golden.call("workflow.plan", {"yaml": "version: 2\n", "actor": OWNER_USER}, label="schema")
    golden.call("workflow.start", {"yaml": _workflow(ALPHA), "actor": OWNER_USER},
                label="no-service")
    golden.call("workflow.list", {"actor": OWNER_USER}, label="no-service")
    for method in ("workflow.status", "workflow.cancel", "workflow.node.inspect"):
        golden.call(method, {"actor": OWNER_USER, "runId": "workflow-missing"},
                    label="no-service")
    golden.call("workflow.history.list", {"actor": OWNER_USER}, label="legacy-history-empty")
    golden.call("workflow.history.status", {"actor": OWNER_USER}, label="missing-run-id")
    for method in ("workflow.complete", "workflow.fail"):
        golden.call(method, {"actor": ALPHA, "sessionRef": SESSIONS["alpha"],
                             "workflowId": "workflow-missing", "nodeId": "work"},
                    label="no-service")
    golden.call("pac.gc.preview", {})
    graph_id = golden.alias(_graph(daemon), "<graph:golden>")
    alpha = {"actor": ALPHA, "sessionRef": SESSIONS["alpha"]}
    golden.call("pac.graph.activate", {"graphId": graph_id}, label="unbound")
    golden.call("pac.graph.activate", {"graphId": graph_id, "actor": BETA,
                                       "sessionRef": SESSIONS["beta"]}, label="not-owner")
    golden.call("pac.graph.activate", {"graphId": graph_id, **alpha})
    golden.call("pac.flag.set", {"graphId": graph_id, "nodeId": "work", **alpha})
    golden.call("pac.flag.reset", {"graphId": graph_id, "nodeId": "work", **alpha})
    golden.call("pac.flag.set", {"graphId": "no-such-graph", "nodeId": "work", **alpha},
                label="missing-graph")
    golden.call("pac.graph.close", {"graphId": graph_id, **alpha})
    golden.call("pac.graph.close", {"graphId": graph_id, **alpha}, label="repeat")
    golden.call("pac.actor.stop", {"graphId": graph_id, "nodeId": "work", **alpha},
                label="missing-actor-name")
    golden.call("pac.actor.stop", {"graphId": graph_id, "actorName": "wf-golden-work", **alpha})
    golden.call("message.pending.list", {"from": ALPHA, "sessionRef": SESSIONS["alpha"]},
                label="pac-notifications")
    return golden


def _node(status: object, node_id: str = "work") -> dict:
    assert isinstance(status, dict), status
    return next(node for node in status["nodes"] if node["nodeId"] == node_id)


def scenario_workflows_live(daemon: GoldenDaemon) -> Golden:
    golden = daemon.golden(GROUP, "workflows-live")
    daemon.enable_workflows()
    beta = {"actor": BETA, "sessionRef": SESSIONS["beta"]}
    owner = {"actor": OWNER_USER}
    golden.call("workflow.list", owner, label="empty")
    start = {"yaml": _workflow(BETA), **owner, "operationKey": "golden-run"}
    started = golden.call("workflow.start", start)
    golden.call("workflow.start", start, label="idempotent-replay")
    run = str(started["graphId"])
    daemon.workflow_tick()
    golden.call("workflow.list", owner)
    golden.call("workflow.list", beta, label="node-owner")
    golden.call("workflow.list", {"actor": GAMMA, "sessionRef": SESSIONS["gamma"]},
                label="non-participant")
    status = golden.call("workflow.status", {**owner, "runId": run})
    golden.call("workflow.status", {"actor": GAMMA, "sessionRef": SESSIONS["gamma"],
                                    "runId": run}, label="non-participant")
    golden.call("workflow.status", {**owner, "runId": "workflow-missing"}, label="missing")
    golden.call("workflow.node.inspect", {**owner, "runId": run, "target": "work"})
    golden.call("workflow.node.inspect", {**owner, "runId": run, "target": "nope"},
                label="missing-node")
    pending = golden.call("message.pending.list", {"from": BETA, "sessionRef": SESSIONS["beta"]},
                          label="dispatch-arrived")
    dispatch = str(pending["messages"][0]["messageId"])
    worker = {"from": BETA, "sessionRef": SESSIONS["beta"]}
    golden.call("message.read_body", {**worker, "messageId": dispatch})
    reply = golden.call("message.reply", {**worker, "messageId": dispatch,
                                          "summary": "worker answer",
                                          "message": "worker answer"}, label="pac-worker")
    assert isinstance(reply, dict), reply
    golden.call("message.reply", {**worker, "messageId": dispatch, "summary": "worker answer",
                                  "message": "worker answer"}, label="pac-worker-repeat")
    golden.call("message.status", {**worker, "messageId": dispatch}, label="dispatch")
    golden.call("message.status", {**worker, "messageId": str(reply["replyMessageId"])},
                label="pac-worker-reply")
    golden.call("message.query", {"from": BETA, "view": "outbox"}, label="pac-worker-reply")
    golden.observe("outbox-row-keys", daemon.outbox_keys())
    golden.call("message.pending.list", worker, label="after-reply")
    request = str(_node(status)["requestId"])
    complete = {**beta, "graphId": run, "nodeId": "work", "requestId": request,
                "reasonRef": "result:golden"}
    golden.call("workflow.complete", {**complete, "requestId": "request-stale"},
                label="stale-request")
    golden.call("workflow.complete", {**complete, "sessionRef": "session-bogus"},
                label="unverified-session")
    golden.call("workflow.complete", complete)
    golden.call("workflow.complete", complete, label="repeat")
    daemon.workflow_tick()
    golden.call("workflow.status", {**owner, "runId": run}, label="after-complete")
    golden.call("workflow.cancel", {**owner, "runId": run}, label="after-complete")
    second = golden.call("workflow.start", {"yaml": _workflow(BETA), **owner,
                                            "operationKey": "golden-run-2"}, label="second")
    second_run = str(second["graphId"])
    daemon.workflow_tick()
    second_status = golden.call("workflow.status", {**owner, "runId": second_run}, label="second")
    golden.call("workflow.fail", {**beta, "graphId": second_run, "nodeId": "work",
                                  "requestId": str(_node(second_status)["requestId"]),
                                  "reasonRef": "result:failed"})
    daemon.workflow_tick()
    golden.call("workflow.status", {**owner, "runId": second_run}, label="after-fail")
    third = golden.call("workflow.start", {"yaml": _workflow(BETA), **owner,
                                           "operationKey": "golden-run-3"}, label="third")
    third_run = str(third["graphId"])
    daemon.workflow_tick()
    golden.call("workflow.cancel", {**beta, "runId": third_run}, label="node-owner")
    golden.call("workflow.cancel", {**owner, "runId": third_run})
    daemon.workflow_tick()
    golden.call("workflow.status", {**owner, "runId": third_run}, label="after-cancel")
    golden.call("workflow.list", owner, label="final")
    golden.call("workflow.history.list", owner, label="legacy-empty")
    golden.call("workflow.history.status", {**owner, "runId": run}, label="legacy-missing")
    golden.call("message.pending.list", worker, label="final")
    golden.observe(
        "user-deliveries",
        [
            {"messageId": r.message_id, "key": r.idempotency_key, "owner": r.owner,
             "sender": r.sender, "conversationId": r.conversation_id}
            for r in daemon.user_delivery.requests
        ],
    )
    return golden


def scenario_agents(daemon: GoldenDaemon) -> Golden:
    """Drive Cell runtime passes explicitly to sample the snapshot before the bind applies."""
    runtime = cell_runtime(daemon.app)
    assert runtime is not None
    registry: CellActorRegistry | None = getattr(daemon.app, "_cell_actor_registry", None)
    assert registry is not None
    golden = daemon.golden(GROUP, "agents")
    golden.call("agent.list", {})
    golden.call("agent.get", {"name": "alpha"})
    golden.call("agent.resolve", {"name": "alpha"})
    golden.call("agent.create", {"name": "delta"})
    golden.call("agent.create", {"name": "delta"}, label="duplicate")
    golden.call("agent.create", {"name": "delta", "existing": "reuse"}, label="reuse")
    golden.call("agent.get", {"name": "nobody"}, label="missing")
    golden.call("agent.list", {}, label="after-create")
    delta = daemon.app.agents.get("delta")
    assert delta is not None

    def applied_revision() -> int:
        snapshot = registry.snapshot(delta.cell_id)
        return snapshot.effective_revision if snapshot is not None else 0

    runtime.run_once()
    wait_until(lambda: applied_revision() == 1)
    golden.call("agent.cell.get", {"name": "delta"})
    golden.call(
        "agent.cell.update",
        {
            "name": "delta",
            "expectedRevision": 1,
            "members": [
                {"ref": "delta", "role": "harness"},
                {"ref": "lark-golden", "role": "adapter"},
            ],
            "params": {
                "cell.entry": "delta",
                "cell.members": {"delta": {}, "lark-golden": {"adapter": "lark-golden"}},
            },
        },
        label="bind-adapter",
    )
    golden.call("agent.cell.get", {"name": "delta"}, label="after-bind")
    golden.call(
        "agent.cell.update",
        {"name": "delta", "expectedRevision": 9, "cellName": "stale"},
        label="cas-conflict",
    )
    golden.call("agent.cell.get", {"name": "nobody"}, label="missing")
    runtime.run_once()
    wait_until(lambda: applied_revision() == 2)
    return golden


SCENARIOS: dict[str, tuple[dict[str, bool], Callable[[GoldenDaemon], Golden]]] = {
    "routines": ({}, scenario_routines),
    "workflows": ({}, scenario_workflows),
    "workflows-live": ({"bound_owner": True}, scenario_workflows_live),
    "agents": ({}, scenario_agents),
}


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_control_golden(
    golden_daemon: Callable[..., GoldenDaemon], name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if name == "agents":
        from mobe.core.domain.cells.runtime.service import CellRuntime

        monkeypatch.setattr(CellRuntime, "start", lambda _runtime: None)
    options, scenario = SCENARIOS[name]
    scenario(golden_daemon(**options)).check()


def _mock_listing_org(daemon, monkeypatch):
    from types import SimpleNamespace

    from mobe.core.domain.cells.kinds.org.network import ipc
    from tests.daemon.org_membership.reads.test_agent_org_labels import _DirectoryFacade

    app = daemon.app
    space_id = str(daemon.uuids())
    org = f"group-{space_id}"
    facade = _DirectoryFacade(owner=f"u.{app.user_id}")
    facade.create_space(org, space_id=space_id)
    monkeypatch.setattr(app, "_require_orgfs_runtime", lambda: SimpleNamespace(facade=facade))
    monkeypatch.setattr(ipc, "ipc_org_list", lambda _app, _params: {
        "orgs": [{"org": org, "spaceId": space_id, "name": "Build team", "role": "owner", "state": "active"}],
    })
    return space_id


def test_agent_org_listing_golden(golden_daemon, monkeypatch):
    daemon = golden_daemon()
    space_id = _mock_listing_org(daemon, monkeypatch)
    golden = daemon.golden(GROUP, "agent-org-listing")
    params = {"name": "alpha"}
    selection = {**params, "org": space_id}
    assert golden.call("agent.org.list", params)["orgs"][0]["listed"] is True
    assert golden.call("agent.org.remove", selection)["changed"] is True
    assert golden.call("agent.org.remove", selection, label="repeat")["changed"] is False
    assert golden.call("agent.org.list", params, label="after-removal")["orgs"][0]["listed"] is False
    assert golden.call("agent.org.add", selection)["changed"] is True
    golden.call("agent.org.add", {**params, "org": "Missing"}, label="not-joined")

    from mobe.core.domain.cells.kinds.org.network.member_agents import listing

    owner = daemon.app.owner
    agent_id = "a." + "a" * 26
    monkeypatch.setattr(listing, "chat_directory_for_app", lambda _app: {
        "targets": [{
            "targetUri": f"agent:{owner}:other-device:{agent_id}", "agentId": agent_id, "displayName": "remote",
        }],
    })
    golden.call("agent.org.list", {"name": "remote"}, label="another-device")
    assert golden.steps[-1]["error"]["data"] == {"deviceId": "other-device"}
    golden.check()


def test_user_agent_listing_does_not_modify_the_registry_or_launch_state(golden_daemon, monkeypatch):
    from tests.support.user_cell.retained import install_retained_user_agent

    daemon = golden_daemon()
    app = daemon.app
    space_id = _mock_listing_org(daemon, monkeypatch)
    agent = install_retained_user_agent(app)
    before = app.agents.get(agent.uri)
    desired = app.desired_state.load()
    running = app._harnesses.status()
    params = {"name": agent.actor, "org": space_id}
    for action, listed in (("remove", False), ("add", True)):
        method = f"agent.org.{action}"
        result = app.handle(method, params, _trusted_message_origin="ipc")
        assert (result["agentId"], result["listed"], result["changed"]) == (agent.agent_id, listed, True)
        with pytest.raises(DaemonRequestError) as rejected:
            app.handle(method, {**params, "displayName": "renamed"}, _trusted_message_origin="ipc")
        assert rejected.value.code == "INVALID_ARGUMENT"
        assert app.agents.get(agent.uri) == before
        assert app.desired_state.load() == desired
        assert app._harnesses.status() == running
    with pytest.raises(DaemonRequestError) as rename:
        app.handle("agent.rename", {"name": agent.actor, "displayName": "renamed"})
    assert rename.value.code == "USER_AGENT_IMMUTABLE"
