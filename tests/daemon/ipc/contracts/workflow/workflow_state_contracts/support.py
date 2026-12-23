"""Producer-shaped workflow state fixtures, payloads, and proxy bindings."""

from __future__ import annotations

from contextlib import closing, contextmanager
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from typing import Any

import yaml

from mobe.core.domain.messaging.dispatch.remote import RemoteWorkflow
from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage
from mobe.core.domain.messaging.inbox.tracking.progress import (
    PROGRESS_INTENT,
    ProgressEvent,
    encode_progress_event,
)
from mobe.core.domain.pac.storage.legacy import cutover
from mobe.core.domain.pac.workflows.runtime import GraphWorkflowService
from mobe.error.pac import PAC_PRINCIPAL_UNVERIFIED
from mobe.error.pac import WORKFLOW_WORKER_RECEIPT_MISMATCH
from mobe.kernel import ipc_errors
from tests.daemon.pac.workflows.delivery.test_pac_remote_workflow import (
    IO as RemoteIO,
    Mesh as RemoteMesh,
    Sender as RemoteSender,
)
from tests.support.application_port import FakeWorkflowPort
from tests.support.golden.app import (
    ALPHA,
    BETA,
    GAMMA,
    OWNER_USER,
    SESSIONS,
    GoldenDaemon,
)
from tests.support.pac import load_authored_workflow

STATE_METHODS = (
    "workflow.status",
    "workflow.node.inspect",
    "workflow.cancel",
    "workflow.history.status",
)
READ_METHODS = frozenset(
    {
        "workflow.status",
        "workflow.node.inspect",
        "workflow.history.status",
    }
)
MUTATING_METHODS = frozenset({"workflow.cancel"})
REQUIRED_PARAM_FIELDS = {
    "workflow.status": {"actor", "sessionRef", "runId"},
    "workflow.node.inspect": {"actor", "sessionRef", "runId", "target"},
    "workflow.cancel": {"actor", "sessionRef", "runId"},
    "workflow.history.status": {"actor", "sessionRef", "runId"},
}
COMMON_ERRORS = frozenset(
    {
        PAC_PRINCIPAL_UNVERIFIED,
        ipc_errors.INVALID_ARGUMENT,
        ipc_errors.DAEMON_RESTORING,
        ipc_errors.DAEMON_ERROR,
    }
)
EXPECTED_ERRORS = {
    "workflow.status": COMMON_ERRORS
    | {
        ipc_errors.WORKFLOW_UNAVAILABLE,
        "WORKFLOW_NOT_FOUND",
        ipc_errors.CALLER_NOT_AUTHORIZED,
        WORKFLOW_WORKER_RECEIPT_MISMATCH,
    },
    "workflow.node.inspect": COMMON_ERRORS
    | {
        ipc_errors.WORKFLOW_UNAVAILABLE,
        "WORKFLOW_NOT_FOUND",
        "WORKFLOW_NODE_NOT_FOUND",
        ipc_errors.CALLER_NOT_AUTHORIZED,
        "WORKFLOW_REMOTE_INVALID",
        WORKFLOW_WORKER_RECEIPT_MISMATCH,
    },
    "workflow.cancel": COMMON_ERRORS
    | {
        ipc_errors.WORKFLOW_UNAVAILABLE,
        "WORKFLOW_NOT_OWNER",
        "WORKFLOW_NOT_FOUND",
        "PAC_GRAPH_OVERLOADED",
        "PAC_GRAPH_PENDING",
        WORKFLOW_WORKER_RECEIPT_MISMATCH,
    },
    "workflow.history.status": COMMON_ERRORS | {"WORKFLOW_NOT_FOUND"},
}
LEGACY_BARRIER_SQL = (
    Path(__file__).resolve().parents[6]
    / "src"
    / "mobe"
    / "core"
    / "domain"
    / "pac"
    / "storage"
    / "legacy_barrier.sql"
)


def params_for(method: str) -> dict[str, Any]:
    values = {
        "workflow.status": {"actor": OWNER_USER, "runId": "wf-1"},
        "workflow.node.inspect": {
            "actor": OWNER_USER,
            "runId": "wf-1",
            "target": "work",
        },
        "workflow.cancel": {"actor": OWNER_USER, "runId": "wf-1"},
        "workflow.history.status": {"actor": OWNER_USER, "runId": "legacy-1"},
    }
    return deepcopy(values[method])


def sample_node(
    *,
    node_id: str = "work",
    owner: str = BETA,
    state: str = "requested",
    flag: bool = False,
    output_text: str | None = None,
    delivery_failure_code: str | None = None,
) -> dict[str, Any]:
    node: dict[str, Any] = {
        "nodeId": node_id,
        "owner": owner,
        "briefRef": f"workflow:wf-1#{node_id}",
        "kind": "task",
        "flag": flag,
        "state": state,
        "requestId": "workflow-request:req-1",
        "deadlineMs": 1_800_003_600_000,
        "timeoutMs": 3_600_000,
        "reasonRef": "result:done" if flag else None,
        "actorNode": None,
        "localHumanCanComplete": False,
        "deliveryState": "failed" if delivery_failure_code else "accepted",
        "messageId": "workflow-msg-1",
    }
    if flag:
        node["flagSetBy"] = owner
        node["flagSetAt"] = 1_800_000_000_500
        node["flagReasonRef"] = "result:done"
    if output_text is not None:
        node["outputText"] = output_text
    if delivery_failure_code is not None:
        node["deliveryFailureCode"] = delivery_failure_code
    return node


def sample_roster(graph_id: str = "wf-1") -> dict[str, Any]:
    return {
        "graphId": graph_id,
        "digest": "a" * 64,
        "nodes": [
            {
                "nodeId": "work",
                "role": "review",
                "owner": BETA,
                "ownership": "borrowed",
                "location": "local",
            }
        ],
    }


def sample_status_result(
    *,
    state: str = "running",
    closed_at: int | None = None,
    reason_ref: str | None = None,
    include_roster: bool = True,
    worker_cleanup: str | None = None,
    parent_graph_id: str | None = None,
    parent_node_id: str | None = None,
    nodes: list[dict[str, Any]] | None = None,
    edges: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "runId": "wf-1",
        "graphId": "wf-1",
        "backend": "pac",
        "name": "sample-flow",
        "state": state,
        "onFailure": "terminate",
        "sender": OWNER_USER,
        "createdAtMs": 1_800_000_000_000,
        "closedAtMs": closed_at,
        "nodes": nodes if nodes is not None else [sample_node()],
        "edges": edges if edges is not None else [],
        "reasonRef": reason_ref,
    }
    if parent_graph_id is not None:
        result["parentGraphId"] = parent_graph_id
        result["parentNodeId"] = parent_node_id
    if include_roster:
        roster = sample_roster("wf-1")
        result["roster"] = roster
        result["rosterDigest"] = roster["digest"]
    if worker_cleanup is not None:
        result["workerCleanup"] = worker_cleanup
    return result


def sample_local_inspect_result(
    *,
    output_text: str | None = None,
    worker_cleanup: str | None = None,
    include_roster: bool = True,
    events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    node = sample_node(
        state="done" if output_text is not None else "requested",
        flag=output_text is not None,
        output_text=output_text,
    )
    results: dict[str, Any] = {
        "replies": [],
        "evidenceRef": node["reasonRef"],
    }
    if output_text is not None:
        results["outputText"] = output_text
    payload: dict[str, Any] = {
        "schemaVersion": 2,
        "backend": "pac",
        "graphId": "wf-1",
        "runId": "wf-1",
        "target": "work",
        "node": deepcopy(node),
        "sender": OWNER_USER,
        "owner": BETA,
        "tracking": deepcopy(node),
        "conversationId": "pac-wf-1",
        "observedAt": 1_800_000_000_200,
        "daemonEpoch": "epoch-1",
        "requestId": node["requestId"],
        "flag": node["flag"],
        "reasonRef": node["reasonRef"],
        "deliveries": [
            {
                "deliveryId": "workflow-msg-1",
                "requestId": "workflow-request:req-1",
                "actor": BETA,
            }
        ],
        "identityAvailable": True,
        "progress": {
            "events": deepcopy(events) if events is not None else [],
            "gaps": False,
            "truncated": False,
        },
        "results": results,
    }
    if include_roster:
        roster = sample_roster("wf-1")
        payload["roster"] = roster
        payload["rosterDigest"] = roster["digest"]
    if worker_cleanup is not None:
        payload["workerCleanup"] = worker_cleanup
    return payload


def sample_remote_inspect_reachable() -> dict[str, Any]:
    return {
        "ok": True,
        "graphId": "wf-remote-1",
        "node": sample_node(owner="agent:op:remote-node:borrowed"),
        "requestId": "workflow-request:req-1",
        "state": "running",
        "sender": OWNER_USER,
        "current": True,
        "return": {"returnState": "not-submitted"},
    }


def sample_remote_inspect_unavailable() -> dict[str, Any]:
    return {
        "ok": True,
        "graphId": "wf-remote-1",
        "requestId": "workflow-request:req-1",
        "current": None,
        "authorityAvailable": False,
        "return": {"returnState": "pending"},
    }


def sample_history_status_result(
    *,
    cutover_cancelled: bool = True,
    with_extra_columns: bool = True,
) -> dict[str, Any]:
    base: dict[str, Any] = {
        "run_id": "legacy-1",
        "name": "legacy-flow",
        "state": "cancelled" if cutover_cancelled else "completed",
        "sender": OWNER_USER,
        "created_at_ms": 1_700_000_000_000,
        "finished_at_ms": 1_700_000_001_000,
        "createdAtMs": 1_700_000_000_000,
        "deliveries": [
            {
                "deliveryId": "msg-legacy-1",
                "actor": BETA,
                "targetRef": "work",
            }
        ],
        "runId": "legacy-1",
        "backend": "legacy-archive",
        "readOnly": True,
        "targets": [
            {
                "run_id": "legacy-1",
                "target": "work",
                "conversation_id": "conv-legacy-1",
                "state": "cancelled" if cutover_cancelled else "done",
                "attempts": 1,
                "deadline_ms": 1_700_000_500_000,
                "next_attempt_ms": None,
                "last_message_id": "msg-legacy-1",
                "reply_excerpt": "partial work",
                "delivered": 1,
                "extend_count": 0,
                "conversationId": "conv-legacy-1",
                "replyExcerpt": "partial work",
                "deadlineMs": 1_700_000_500_000,
                "extendCount": 0,
            }
        ],
        "priorState": "running" if cutover_cancelled else "completed",
        "cutoverReason": (
            "unfinished tracking terminated without replay"
            if cutover_cancelled
            else None
        ),
    }
    if with_extra_columns:
        base["yaml_text"] = "version: 1\nname: legacy-flow\n"
        base["nonce"] = "nonce-1"
        base["report_text"] = None
        base["dispatch_warnings"] = "[]"
    return base


def result_for(method: str) -> dict[str, Any]:
    if method == "workflow.status":
        return sample_status_result()
    if method == "workflow.cancel":
        return sample_status_result(
            state="cancelled",
            closed_at=1_800_000_000_500,
            reason_ref="workflow:cancelled",
            worker_cleanup="complete",
        )
    if method == "workflow.node.inspect":
        return sample_local_inspect_result()
    if method == "workflow.history.status":
        return sample_history_status_result()
    raise KeyError(method)


class ProxyApp(FakeWorkflowPort):
    def __init__(
        self,
        *,
        result: Any = None,
        error: BaseException | None = None,
    ) -> None:
        self.owner = "op"
        self.result = result
        self.error = error
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def workflow_status_group(
        self, method: str, params: dict[str, Any]
    ) -> Any:
        self.calls.append((method, params))
        if self.error is not None:
            raise self.error
        return deepcopy(
            result_for(method) if self.result is None else self.result
        )


def wire(app: Any, method: str, params: Any) -> dict[str, Any]:
    frame = {"version": 1, "id": "b5b", "method": method, "params": params}
    return app._response(json.dumps(frame).encode("utf-8"))


def caller_claims(name: str) -> dict[str, str]:
    uris = {"alpha": ALPHA, "beta": BETA, "gamma": GAMMA}
    return {"actor": uris[name], "sessionRef": SESSIONS[name]}


def single_node_workflow_yaml(
    owner: str = BETA, *, name: str = "state-flow"
) -> str:
    return yaml.safe_dump(
        {
            "version": 2,
            "name": name,
            "nodes": [
                {
                    "id": "work",
                    "owner": owner,
                    "task": "complete task",
                    "role": "review",
                }
            ],
        }
    )


def two_node_workflow_yaml(
    first_owner: str = ALPHA,
    second_owner: str = BETA,
    *,
    name: str = "two-node-flow",
) -> str:
    return yaml.safe_dump(
        {
            "version": 2,
            "name": name,
            "nodes": [
                {
                    "id": "step-a",
                    "owner": first_owner,
                    "task": "first stage",
                    "role": "review",
                },
                {
                    "id": "step-b",
                    "owner": second_owner,
                    "task": "second stage",
                    "role": "review",
                    "after": ["step-a"],
                },
            ],
        }
    )


def start_live_workflow(
    daemon: GoldenDaemon,
    *,
    yaml_text: str | None = None,
    starter: dict[str, str] | None = None,
    operation_key: str = "b5b-run",
    tick: bool = True,
) -> str:
    params: dict[str, Any] = {
        **(starter or {"actor": OWNER_USER}),
        "yaml": yaml_text or single_node_workflow_yaml(),
        "operationKey": operation_key,
    }
    started = daemon.app.handle("workflow.start", params)
    run_id = str(started["graphId"])
    if tick:
        daemon.workflow_tick()
    return run_id


def record_progress_event(
    daemon: GoldenDaemon,
    *,
    graph_id: str,
    delivery_id: str,
    actor: str = BETA,
    seq: int = 0,
    summary: str = "running check",
    emitted_at_ms: int = 1_800_000_000_100,
) -> dict[str, Any]:
    conversation = f"pac-{graph_id}"
    event = ProgressEvent(
        delivery_id=delivery_id,
        conversation_id=conversation,
        actor=actor,
        harness="pi",
        phase="tool-call",
        seq=seq,
        emitted_at_ms=emitted_at_ms,
        summary=summary,
        tool_call_id=f"call-{seq}",
        tool_name="read_file",
    )
    stored = daemon.app._inbox.receive_progress_event(
        InboxMessage(
            message_id=f"progress:{delivery_id}:{seq}",
            conversation_id=conversation,
            sender=actor,
            recipient=daemon.app._dispatch_service_actor,
            payload=encode_progress_event(event),
            intent=PROGRESS_INTENT,
            lifecycle=DeliveryLifecycle.ONLINE_ONLY,
            created_at_ms=emitted_at_ms,
        )
    )
    assert stored is True
    return event.to_payload_dict()


@contextmanager
def sqlite_db(path: Path):
    with closing(sqlite3.connect(path)) as db:
        with db:
            yield db


def seed_full_legacy_archive(
    state_dir: Path,
    *,
    owner_sender: str = OWNER_USER,
    agent_sender: str = ALPHA,
    run_cutover: bool = True,
    cutover_at_ms: int = 1_700_000_009_000,
) -> Path:
    path = state_dir / "workflows.sqlite3"
    schema = LEGACY_BARRIER_SQL.read_text(encoding="utf-8")
    with sqlite_db(path) as db:
        db.executescript(schema)
        db.execute(
            "INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                "legacy-active",
                "active-flow",
                "version: 1\nname: active-flow\n",
                owner_sender,
                "nonce-active",
                "running",
                None,
                "[]",
                1_700_000_001_000,
                None,
            ),
        )
        db.execute(
            "INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                "legacy-done",
                "done-flow",
                "version: 1\nname: done-flow\n",
                agent_sender,
                "nonce-done",
                "completed",
                "done report",
                "[]",
                1_700_000_002_000,
                1_700_000_003_000,
            ),
        )
        db.execute(
            "INSERT INTO targets VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                "legacy-active",
                "work",
                "conv-active",
                "awaiting",
                2,
                1_700_000_100_000,
                None,
                "msg-active-1",
                "partial result",
                1,
                1,
            ),
        )
        db.execute(
            "INSERT INTO targets VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                "legacy-done",
                "work",
                "conv-done",
                "done",
                1,
                1_700_000_200_000,
                None,
                "msg-done-1",
                "verified result",
                1,
                0,
            ),
        )
        db.execute(
            "INSERT INTO workflow_node_deliveries VALUES (?,?,?,?,?)",
            (
                "msg-active-1",
                "legacy-active",
                "work",
                BETA,
                1_700_000_001_500,
            ),
        )
        db.execute(
            "INSERT INTO workflow_node_deliveries VALUES (?,?,?,?,?)",
            (
                "msg-done-1",
                "legacy-done",
                "work",
                agent_sender,
                1_700_000_002_500,
            ),
        )
    if run_cutover:
        cutover(state_dir, at=cutover_at_ms)
    return path


def seed_minimal_legacy_archive(
    state_dir: Path,
    *,
    rows: list[tuple[Any, ...]],
) -> Path:
    path = state_dir / "workflows.sqlite3"
    with sqlite_db(path) as db:
        db.execute(
            "CREATE TABLE runs("
            "run_id TEXT PRIMARY KEY,"
            "name TEXT,"
            "state TEXT,"
            "sender TEXT,"
            "created_at_ms INTEGER,"
            "finished_at_ms INTEGER)"
        )
        db.executemany(
            "INSERT INTO runs VALUES (?,?,?,?,?,?)",
            rows,
        )
    return path


@contextmanager
def remote_inspect_fixture(
    daemon: GoldenDaemon,
    tmp_path: Path,
    actor_host: Any,
):
    mesh = RemoteMesh()
    daemon.enable_workflows()
    executor_app = daemon.app
    executor_remote = RemoteWorkflow(executor_app, mesh)
    executor_app._remote_workflow = executor_remote

    origin_state = tmp_path / "origin-node"
    origin = SimpleNamespace(
        owner=executor_app.owner,
        node_id="origin-node",
        state_dir=origin_state,
        _dispatch_service_actor=f"agent:{executor_app.owner}:origin-node:dispatch-coordinator",
        _log=lambda *args, **kwargs: None,
        _pac_notification_io=RemoteIO(),
        _agent_session_domains=SimpleNamespace(
            actor_hosts=SimpleNamespace(host_for=lambda _owner: actor_host),
        ),
        agents=SimpleNamespace(get=lambda _uri: None),
        _resolve_send_sender=lambda uri: uri,
    )
    origin._workflow_service = GraphWorkflowService(
        state_dir=origin_state,
        owner=executor_app.owner,
        machine="origin-node",
        sender=RemoteSender(origin),
        start_thread=False,
        load_authored=load_authored_workflow,
    )
    origin.remote = RemoteWorkflow(origin, mesh)
    try:
        graph_id = origin._workflow_service.start(
            yaml_text=yaml.safe_dump(
                {
                    "version": 2,
                    "name": "remote-inspect",
                    "nodes": [
                        {
                            "id": "work",
                            "owner": BETA,
                            "task": "remote work",
                            "role": "review",
                        }
                    ],
                }
            ),
            sender=OWNER_USER,
        )["graphId"]
        origin._workflow_service._tick()
        grant = executor_remote._lookup(
            graph_id=graph_id, node_id="work", actor=BETA
        )
        assert grant is not None
        yield origin, executor_app, mesh, graph_id, grant
    finally:
        origin.remote.close()
        origin._workflow_service.close()
        executor_remote.close()
        executor_app._remote_workflow = None


__all__ = [
    "ALPHA",
    "BETA",
    "COMMON_ERRORS",
    "EXPECTED_ERRORS",
    "GAMMA",
    "MUTATING_METHODS",
    "OWNER_USER",
    "ProxyApp",
    "READ_METHODS",
    "REQUIRED_PARAM_FIELDS",
    "SESSIONS",
    "STATE_METHODS",
    "caller_claims",
    "params_for",
    "record_progress_event",
    "remote_inspect_fixture",
    "result_for",
    "sample_history_status_result",
    "sample_local_inspect_result",
    "sample_node",
    "sample_remote_inspect_reachable",
    "sample_remote_inspect_unavailable",
    "sample_roster",
    "sample_status_result",
    "seed_full_legacy_archive",
    "seed_minimal_legacy_archive",
    "single_node_workflow_yaml",
    "sqlite_db",
    "start_live_workflow",
    "two_node_workflow_yaml",
    "wire",
]
