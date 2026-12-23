# Decision record (file header; no inline comments by repository rule):
# - B5b test-only slice pins the five fenced PAC write methods served by
#   DaemonApplication.dispatch_pac_write without assuming global catalog counts that
#   parallel B5a or workflow-status workers also change.
# - Real fixtures reuse repository helpers (daemon_dependencies,
#   bring_member_online, PacGraphAuthority, GraphWorkflowService, RemoteWorkflow,
#   Mesh, IO, load_authored_workflow) under isolated pytest tmp_path roots so no
#   test touches live daemon state, HOME, credentials, or user config.
"""Fixtures, producer-shaped inputs, results, and recording bindings for B5b."""

from __future__ import annotations
from tests.support.actor_hosts import module_actor_host_registry

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest
import yaml

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.domain.messaging.dispatch.remote import RemoteWorkflow
from mobe.core.domain.messaging.inbox import InboxService, MemoryDeliveryTransport
from mobe.core.domain.pac.graphs.authority import PacGraphAuthority
from mobe.core.domain.pac.graphs.edits import (
    activate_graph,
    add_edge,
    add_node,
    create_graph,
)
from mobe.core.domain.pac.graphs.reactor import NullSender
from mobe.core.domain.pac.storage.store import PacGraphStore, default_database_path
from mobe.core.domain.pac.workflows.runtime import GraphWorkflowService
from mobe.error.pac import (
    PAC_EXPANSION_INVALID,
    PAC_EXPANSION_SYSTEM_NODE,
    PAC_FLAG_ALREADY_SET,
    PAC_FLAG_NOT_OWNER,
    PAC_FLAG_NOT_SET,
    PAC_GRAPH_CLOSED,
    PAC_GRAPH_NOT_ACTIVE,
    PAC_GRAPH_NOT_FOUND,
    PAC_GRAPH_NOT_OWNER,
    PAC_NODE_NOT_FOUND,
)
from mobe.kernel import ipc_errors
from tests.daemon.pac.workflows.delivery.test_pac_remote_workflow import IO, Mesh
from tests.support.application_port.pac.control import FakePacControlPort
from tests.support.members import bring_member_online
from tests.support.pac import load_authored_workflow

OWNER = "acme"
MACHINE = "pac-node"

PAC_CONTROL_METHODS = (
    "pac.flag.set",
    "pac.flag.reset",
    "pac.graph.activate",
    "pac.graph.close",
    "pac.actor.stop",
)

PARAM_FIELDS = {
    "pac.flag.set": {
        "actor",
        "sessionRef",
        "graphId",
        "nodeId",
        "reasonRef",
        "expectedRequest",
    },
    "pac.flag.reset": {
        "actor",
        "sessionRef",
        "graphId",
        "nodeId",
        "reasonRef",
    },
    "pac.graph.activate": {"actor", "sessionRef", "graphId"},
    "pac.graph.close": {"actor", "sessionRef", "graphId"},
    "pac.actor.stop": {"actor", "sessionRef", "graphId", "actorName"},
}

COMMON_ERRORS = frozenset(
    {
        ipc_errors.INVALID_ARGUMENT,
        ipc_errors.CALLER_NOT_AUTHORIZED,
        ipc_errors.WORKFLOW_UNAVAILABLE,
        PAC_GRAPH_NOT_FOUND,
        "PAC_GRAPH_OVERLOADED",
        "PAC_GRAPH_PENDING",
        ipc_errors.DAEMON_RESTORING,
        ipc_errors.DAEMON_ERROR,
    }
)

EXPECTED_ERRORS = {
    "pac.flag.set": COMMON_ERRORS
    | {
        PAC_GRAPH_CLOSED,
        PAC_GRAPH_NOT_ACTIVE,
        PAC_FLAG_NOT_OWNER,
        PAC_FLAG_ALREADY_SET,
        PAC_EXPANSION_SYSTEM_NODE,
        PAC_EXPANSION_INVALID,
        "WORKFLOW_REQUEST_STALE",
        "WORKFLOW_DEADLINE_EXPIRED",
        "WORKFLOW_OUTPUT_INVALID",
        "WORKFLOW_OUTCOME_CONFLICT",
        "WORKFLOW_REMOTE_INVALID",
        "WORKFLOW_REMOTE_UNAVAILABLE",
    },
    "pac.flag.reset": COMMON_ERRORS
    | {
        PAC_GRAPH_CLOSED,
        PAC_GRAPH_NOT_ACTIVE,
        PAC_FLAG_NOT_OWNER,
        PAC_FLAG_NOT_SET,
        PAC_EXPANSION_SYSTEM_NODE,
        "PAC_EXPANSION_ALREADY_BOUND",
        "WORKFLOW_REQUEST_STALE",
        "WORKFLOW_OUTCOME_CONFLICT",
        "WORKFLOW_REMOTE_INVALID",
        "WORKFLOW_REMOTE_UNAVAILABLE",
    },
    "pac.graph.activate": COMMON_ERRORS
    | {
        PAC_GRAPH_NOT_OWNER,
        PAC_GRAPH_CLOSED,
    },
    "pac.graph.close": COMMON_ERRORS
    | {
        PAC_GRAPH_NOT_OWNER,
    },
    "pac.actor.stop": COMMON_ERRORS
    | {
        PAC_GRAPH_NOT_OWNER,
        PAC_NODE_NOT_FOUND,
    },
}


def params_for(method: str) -> dict[str, Any]:
    actor = f"agent:{OWNER}:{MACHINE}:kanban"
    values = {
        "pac.flag.set": {
            "actor": actor,
            "sessionRef": "session-kanban",
            "graphId": "graph-1",
            "nodeId": "own",
            "reasonRef": "evidence:1",
            "expectedRequest": "req-1",
        },
        "pac.flag.reset": {
            "actor": actor,
            "sessionRef": "session-kanban",
            "graphId": "graph-1",
            "nodeId": "own",
            "reasonRef": "rework:1",
        },
        "pac.graph.activate": {
            "actor": actor,
            "sessionRef": "session-kanban",
            "graphId": "graph-1",
        },
        "pac.graph.close": {
            "actor": actor,
            "sessionRef": "session-kanban",
            "graphId": "graph-1",
        },
        "pac.actor.stop": {
            "actor": actor,
            "sessionRef": "session-kanban",
            "graphId": "graph-1",
            "actorName": "run-worker",
        },
    }
    return deepcopy(values[method])


def sample_event(action: str = "set") -> dict[str, Any]:
    return {
        "eventId": "evt-1",
        "graphId": "graph-1",
        "nodeId": "own",
        "action": action,
        "actor": f"agent:{OWNER}:{MACHINE}:kanban",
        "at": 1_800_000_000_000,
        "version": 4,
    }


def sample_notification() -> dict[str, Any]:
    return {
        "eventId": "evt-1",
        "edge": "own -> downstream",
        "kind": "turn",
        "recipient": f"agent:{OWNER}:{MACHINE}:other-bot",
        "node": "downstream",
        "text": "turn:downstream r#downstream (event evt-1)",
    }


def sample_graph(*, active: bool = True, closed: bool = False) -> dict[str, Any]:
    actor = f"agent:{OWNER}:{MACHINE}:kanban"
    return {
        "ok": True,
        "graphId": "graph-1",
        "name": "sample",
        "version": 4,
        "createdBy": actor,
        "active": {"at": 1_800_000_000_000, "by": actor} if active else None,
        "closed": {"at": 1_800_000_000_100, "by": actor} if closed else None,
        "nodes": [
            {
                "nodeId": "own",
                "owner": actor,
                "briefRef": "r#own",
                "kind": "task",
                "flag": False,
            }
        ],
        "edges": [],
    }


def result_for(method: str) -> dict[str, Any]:
    values = {
        "pac.flag.set": {
            "ok": True,
            "event": sample_event("set"),
            "notifications": [],
            "delivered": 0,
            "undelivered": 0,
        },
        "pac.flag.reset": {
            "ok": True,
            "event": sample_event("reset"),
            "notifications": [],
            "delivered": 0,
            "undelivered": 0,
        },
        "pac.graph.activate": sample_graph(active=True, closed=False),
        "pac.graph.close": sample_graph(active=True, closed=True),
        "pac.actor.stop": {
            "ok": True,
            "graphId": "graph-1",
            "actorName": "run-worker",
            "desired": "down",
        },
    }
    return deepcopy(values[method])


class ProxyApp(FakePacControlPort):
    """Recording application stand-in for B5b declaration and folding tests."""

    def __init__(
        self,
        *,
        result: Any = None,
        error: BaseException | None = None,
    ) -> None:
        self.owner = OWNER
        self.node_id = MACHINE
        self.result = result
        self.error = error
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def dispatch_pac_write(self, method: str, params: dict[str, Any]) -> Any:
        self.calls.append((method, params))
        if self.error is not None:
            raise self.error
        return deepcopy(result_for(method) if self.result is None else self.result)


class _StubHarnesses:
    def status(self) -> tuple[()]:
        return ()


class _StubPresence:
    def actor_online(self, _actor: str) -> bool:
        return True

    def online_actors(self) -> tuple[()]:
        return ()

    def online_mailboxes(self) -> tuple[()]:
        return ()


class _OriginSender(NullSender):
    def __init__(self, app: DaemonApplication) -> None:
        super().__init__()
        self.app = app

    def send_workflow_request(self, request: dict[str, Any], **kwargs: Any) -> Any:
        assert self.app._remote_workflow is not None
        return self.app._remote_workflow.send(request, **kwargs)


def isolate_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    home = tmp_path / "mobe"
    state = tmp_path / "state"
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    (home / "settings.json").write_text(
        json.dumps({"version": 1, "owner": OWNER}), encoding="utf-8"
    )
    for key, value in {
        "HOME": str(tmp_path / "os-home"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_STATE_HOME": str(tmp_path / "xdg-state"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "MOBE_HOME": str(home),
        "HARNESS_STATE_DIR": str(state),
        "MOBE_OWNER": OWNER,
        "MOBE_NETWORK_ISOLATED": "1",
        "MOBE_ZENOH_LISTEN": "",
        "MOBE_ZENOH_CONNECT": "",
    }.items():
        monkeypatch.setenv(key, value)
    for key in (
        "DBUS_SESSION_BUS_ADDRESS",
        "HARNESS_SOCKET_PATH",
        "HARNESS_CONFIG",
        "MOBE_WORKER_ACTOR",
        "MOBE_WORKER_SESSION_REF",
        "MOBE_MANAGED_WORKER",
    ):
        monkeypatch.delenv(key, raising=False)
    return home, state


def _make_app(
    root: Path,
    *,
    node_id: str,
    notification_io: Any = None,
) -> DaemonApplication:
    home = root / "mobe"
    state = root / "state"
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    (home / "settings.json").write_text(
        json.dumps({"version": 1, "owner": OWNER}), encoding="utf-8"
    )
    app = DaemonApplication(
        state_dir=state,
        socket_path=root / "d.sock",
        mobe_home=home,
        node_id=node_id,
        owner=OWNER,
        **daemon_dependencies(),
    )
    app._harnesses = _StubHarnesses()  # type: ignore[assignment]
    app._presence = _StubPresence()  # type: ignore[assignment]
    app._inbox = InboxService(root / "inbox.sqlite3", MemoryDeliveryTransport())
    app._pac_notification_io = notification_io
    app._restore_done.set()
    return app


def _close_app(app: DaemonApplication) -> None:
    if app._inbox is not None:
        app._inbox.close()
    app._agent_session_domains.close(shutdown_hosts=False)
    app._close()
    app._close_home_lease()


@dataclass
class PacWorld:
    app: DaemonApplication
    store: PacGraphStore
    mode: str
    owner_actor: str
    sibling_actor: str
    owner_claims: dict[str, str]
    sibling_claims: dict[str, str]
    active_graph_id: str
    inactive_graph_id: str
    actor_name: str


def _seed_graph(
    store: PacGraphStore,
    state_dir: Path,
    *,
    name: str,
    creator: str,
    downstream_owner: str,
    actor_name: str,
    activate: bool,
    operation_key: str | None = None,
) -> str:
    graph_id = create_graph(
        store,
        name=name,
        created_by=creator,
        operation_key=operation_key,
    )["graphId"]
    version = 1
    version = add_node(
        store,
        state_dir,
        graph_id=graph_id,
        node_id="own",
        owner=creator,
        brief_ref="r#own",
        expect_version=version,
    )["version"]
    version = add_node(
        store,
        state_dir,
        graph_id=graph_id,
        node_id="solo",
        owner=creator,
        brief_ref="r#solo",
        expect_version=version,
    )["version"]
    version = add_node(
        store,
        state_dir,
        graph_id=graph_id,
        node_id="downstream",
        owner=downstream_owner,
        brief_ref="r#downstream",
        expect_version=version,
    )["version"]
    version = add_node(
        store,
        state_dir,
        graph_id=graph_id,
        node_id="worker",
        owner=creator,
        brief_ref="r#worker",
        kind="actor",
        actor_name=actor_name,
        launch_ref="r#launch",
        expect_version=version,
    )["version"]
    add_edge(
        store,
        graph_id=graph_id,
        from_node="own",
        to_node="downstream",
        kind="forward",
        expect_version=version,
    )
    if activate:
        activate_graph(store, graph_id, actor=creator)
    return graph_id


@contextmanager
def open_pac_world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    mode: str = "direct",
    notification_io: Any = None,
) -> Iterator[PacWorld]:
    isolate_env(tmp_path, monkeypatch)
    app = _make_app(tmp_path, node_id=MACHINE, notification_io=notification_io)
    authority: PacGraphAuthority | None = None
    store: PacGraphStore | None = None
    try:
        owner_actor = bring_member_online(app, "kanban", "session-kanban", cwd="/work")
        sibling_actor = bring_member_online(
            app, "other-bot", "session-sibling", cwd="/work"
        )
        database = default_database_path(app.state_dir)
        store = PacGraphStore(database)
        active_graph_id = _seed_graph(
            store,
            app.state_dir,
            name="active",
            creator=owner_actor,
            downstream_owner=sibling_actor,
            actor_name="run-worker",
            activate=True,
            operation_key="op-active",
        )
        inactive_graph_id = _seed_graph(
            store,
            app.state_dir,
            name="inactive",
            creator=owner_actor,
            downstream_owner=sibling_actor,
            actor_name="idle-worker",
            activate=False,
        )
        if mode == "authority":
            authority = PacGraphAuthority(
                database,
                NullSender(),
                agent_reader=app.agents.current,
            actor_host_fallback=module_actor_host_registry)
            app._pac_graph_authority = authority
        yield PacWorld(
            app=app,
            store=store,
            mode=mode,
            owner_actor=owner_actor,
            sibling_actor=sibling_actor,
            owner_claims={
                "actor": f"agent:{OWNER}:{MACHINE}:kanban",
                "sessionRef": "session-kanban",
            },
            sibling_claims={
                "actor": f"agent:{OWNER}:{MACHINE}:other-bot",
                "sessionRef": "session-sibling",
            },
            active_graph_id=active_graph_id,
            inactive_graph_id=inactive_graph_id,
            actor_name="run-worker",
        )
    finally:
        if store is not None:
            store.close()
        if authority is not None:
            assert authority.close()
            app._pac_graph_authority = None
        _close_app(app)


@dataclass
class RemotePacPair:
    origin: DaemonApplication
    executor: DaemonApplication
    mesh: Mesh
    graph_id: str
    grant: dict[str, Any]
    executor_actor: str
    executor_claims: dict[str, str]


@contextmanager
def open_remote_pac_pair(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[RemotePacPair]:
    isolate_env(tmp_path / "env", monkeypatch)
    mesh = Mesh()
    origin = _make_app(tmp_path / "origin", node_id="origin", notification_io=IO())
    executor = _make_app(
        tmp_path / "executor", node_id="executor", notification_io=IO()
    )
    try:
        executor_actor = bring_member_online(
            executor, "borrowed", "remote-session-1", cwd="/work"
        )
        origin._workflow_service = GraphWorkflowService(
            state_dir=origin.state_dir,
            owner=OWNER,
            machine="origin",
            sender=_OriginSender(origin),
            start_thread=False,
            load_authored=load_authored_workflow,
        )
        executor._workflow_service = GraphWorkflowService(
            state_dir=executor.state_dir,
            owner=OWNER,
            machine="executor",
            sender=_OriginSender(executor),
            start_thread=False,
            load_authored=load_authored_workflow,
        )
        origin._remote_workflow = RemoteWorkflow(origin, mesh)
        executor._remote_workflow = RemoteWorkflow(executor, mesh)
        graph_id = origin._workflow_service.start(
            yaml_text=yaml.safe_dump(
                {
                    "version": 2,
                    "name": "remote-pac-write",
                    "nodes": [
                        {
                            "id": "work",
                            "owner": executor_actor,
                            "task": "complete remote work",
                            "timeout": "5m",
                        },
                        {
                            "id": "accept",
                            "kind": "end",
                            "owner": f"user:{OWNER}",
                            "task": "accept remote work",
                            "after": ["work"],
                        },
                    ],
                }
            ),
            sender=f"user:{OWNER}",
        )["graphId"]
        origin._workflow_service._tick()
        message_id = next(iter(executor._pac_notification_io.messages))
        grant = executor._remote_workflow._lookup(message_id=message_id)
        assert grant is not None
        assert grant["graphId"] == graph_id
        yield RemotePacPair(
            origin=origin,
            executor=executor,
            mesh=mesh,
            graph_id=graph_id,
            grant=grant,
            executor_actor=executor_actor,
            executor_claims={
                "actor": f"agent:{OWNER}:executor:borrowed",
                "sessionRef": "remote-session-1",
            },
        )
    finally:
        for app in (origin, executor):
            if app._remote_workflow is not None:
                app._remote_workflow.close()
                app._remote_workflow = None
            if app._workflow_service is not None:
                assert app._workflow_service.close()
                app._workflow_service = None
            _close_app(app)


def make_delivery_io() -> SimpleNamespace:
    return SimpleNamespace(
        derive_summary=IO.derive_summary,
        deliver=lambda **kwargs: SimpleNamespace(message_id=f"msg:{kwargs['effect_id']}"),
    )


__all__ = [
    "COMMON_ERRORS",
    "EXPECTED_ERRORS",
    "MACHINE",
    "OWNER",
    "PAC_CONTROL_METHODS",
    "PARAM_FIELDS",
    "PacWorld",
    "ProxyApp",
    "RemotePacPair",
    "isolate_env",
    "make_delivery_io",
    "open_pac_world",
    "open_remote_pac_pair",
    "params_for",
    "result_for",
    "sample_event",
    "sample_graph",
    "sample_notification",
]
