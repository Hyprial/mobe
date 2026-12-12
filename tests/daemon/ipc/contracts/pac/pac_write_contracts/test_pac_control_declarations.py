# Decision record (file header; no inline comments by repository rule):
# - B5b declaration assertions stay strictly scoped to the five PAC write
#   methods and the PAC family so parallel B5a and workflow-status slices do
#   not cause global-count collisions.
# - Handler-owned IPC validation and IPC-only exposure are pinned explicitly:
#   legacy callers supply open objects and rely on _pac_bound_caller running
#   before field-level _required_string checks.
"""B5b PAC write declarations, migration accounting, result variants, and router retirement."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from mobe.core.edge.api.ipc import router as ipc_router
from mobe.core.edge.api.request_catalog import (
    METHOD_REGISTRY,
    MIGRATED_FAMILIES,
    MIGRATED_METHODS,
)
from mobe.core.edge.api.request_catalog.migration import ROUTER_ONLY_METHODS
from mobe.kernel import DaemonRequestError, ipc_errors

from .support import (
    PAC_CONTROL_METHODS,
    PARAM_FIELDS,
    ProxyApp,
    params_for,
    result_for,
    sample_event,
    sample_graph,
    sample_notification,
)

ROOT = Path(__file__).resolve().parents[6]


def _binding(method: str):
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None, method
    return binding


def test_b5b_pac_methods_cross_from_router_only_to_declarations() -> None:
    expected = set(PAC_CONTROL_METHODS)
    assert expected <= set(METHOD_REGISTRY.names)
    assert expected <= MIGRATED_METHODS
    assert expected.isdisjoint(ROUTER_ONLY_METHODS)
    baseline = json.loads(
        (ROOT / "scripts/ci/legacy-method-baseline.json").read_text(encoding="utf-8")
    )
    assert expected.isdisjoint(baseline["methods"])


def test_pac_family_is_completely_declared_after_b5b() -> None:
    assert "pac" in MIGRATED_FAMILIES
    assert {name for name in METHOD_REGISTRY.names if name.startswith("pac.")} == {
        "pac.gc.preview",
        *PAC_CONTROL_METHODS,
    }


def test_architecture_baseline_drops_undeclared_pac_write_rows() -> None:
    findings = json.loads(
        (ROOT / "scripts/ci/daemon-request-architecture-baseline.json").read_text(
            encoding="utf-8"
        )
    )["findings"]
    undeclared = [row for row in findings if row["kind"] == "undeclared-method"]
    assert not any(
        any(method in row["subject"] for method in PAC_CONTROL_METHODS)
        for row in undeclared
    )


@pytest.mark.parametrize("method", PAC_CONTROL_METHODS)
def test_declarations_keep_ipc_only_handler_validation_and_mutation_semantics(
    method: str,
) -> None:
    spec = _binding(method).spec
    assert spec.owner == "daemon.pac"
    assert spec.mode == "unary"
    assert spec.http_exposed is False
    assert spec.http_binding is None
    assert spec.ipc_param_validation == "handler"
    assert spec.confirmation == "none"
    assert spec.mutates is True
    assert spec.retry == "never"
    assert spec.idempotency is not None
    assert spec.idempotency.mode == "never"
    assert "bound-agent" in spec.audience
    assert "gui-session" not in spec.audience
    assert spec.result_schema


@pytest.mark.parametrize("method", PAC_CONTROL_METHODS)
def test_open_legacy_params_are_copied_and_delegated_to_ipc_pac_write(
    method: str,
) -> None:
    spec = _binding(method).spec
    assert spec.params_schema["type"] == "object"
    assert PARAM_FIELDS[method] <= set(spec.params_schema["properties"])
    assert spec.params_schema.get("additionalProperties") is not False
    params = params_for(method)
    params["legacyExtension"] = {"any": [None, True, 3, "value"]}
    assert Draft202012Validator(spec.params_schema).is_valid(params)
    app = ProxyApp()

    actual = METHOD_REGISTRY.invoke(
        app,
        method,
        MappingProxyType(params),
        trusted_message_origin="ipc",
    )

    assert actual == result_for(method)
    assert app.calls == [(method, params)]
    assert type(app.calls[0][1]) is dict


@pytest.mark.parametrize(
    ("method", "result"),
    [
        (
            "pac.flag.set",
            {
                "ok": True,
                "event": sample_event("set"),
                "notifications": [sample_notification()],
                "delivered": 1,
                "undelivered": 0,
            },
        ),
        (
            "pac.flag.set",
            {
                "ok": True,
                "event": sample_event("set"),
                "notifications": [
                    {**sample_notification(), "round": 2, "plan": {"mode": "turn"}}
                ],
                "delivered": 0,
                "undelivered": 1,
                "deliveryError": "RuntimeError: PAC typed inbox delivery is unavailable",
            },
        ),
        (
            "pac.flag.set",
            {
                "ok": True,
                "event": sample_event("set"),
                "notifications": [sample_notification()],
                "delivered": 0,
                "undelivered": 1,
                "deliveryPending": True,
            },
        ),
        (
            "pac.flag.set",
            {
                "ok": True,
                "event": sample_event("set"),
                "notifications": [],
                "delivered": 0,
                "undelivered": 0,
                "deliveryPending": False,
            },
        ),
        (
            "pac.flag.set",
            {
                "ok": True,
                "eventId": "evt-1",
                "requestId": "req-1",
                "event": sample_event("set"),
                "returnState": "accepted",
            },
        ),
        (
            "pac.flag.set",
            {
                "ok": True,
                "requestId": "req-1",
                "returnState": "pending",
            },
        ),
        (
            "pac.flag.reset",
            {
                "ok": True,
                "event": sample_event("reset"),
                "notifications": [
                    {**sample_notification(), "kind": "withdraw"}
                ],
                "delivered": 0,
                "undelivered": 1,
                "deliveryError": "RuntimeError: PAC typed inbox delivery is unavailable",
            },
        ),
        (
            "pac.flag.reset",
            {
                "ok": True,
                "event": sample_event("reset"),
                "notifications": [],
                "delivered": 0,
                "undelivered": 0,
                "deliveryPending": False,
            },
        ),
        (
            "pac.flag.reset",
            {
                "ok": True,
                "eventId": "evt-2",
                "requestId": "req-1",
                "event": sample_event("reset"),
            },
        ),
    ],
    ids=[
        "set-direct-delivered",
        "set-direct-delivery-error",
        "set-authority-pending-true",
        "set-authority-pending-false",
        "set-remote-accepted",
        "set-remote-pending",
        "reset-direct-delivery-error",
        "reset-authority-pending-false",
        "reset-remote-receipt",
    ],
)
def test_flag_result_variants_survive_direct_authority_and_remote_receipts(
    method: str, result: dict[str, Any]
) -> None:
    app = ProxyApp(result=result)
    assert METHOD_REGISTRY.invoke(app, method, params_for(method)) == result


@pytest.mark.parametrize(
    ("method", "result"),
    [
        (
            "pac.graph.activate",
            {
                **sample_graph(active=True, closed=False),
                "operationKey": "op-active",
                "nodes": [
                    {
                        "nodeId": "own",
                        "owner": "agent:acme:pac-node:kanban",
                        "briefRef": "r#own",
                        "kind": "task",
                        "flag": True,
                        "flagSetBy": "agent:acme:pac-node:kanban",
                        "flagSetAt": 1_800_000_000_050,
                        "flagReasonRef": "evidence:1",
                        "requires": {"tier": "fast"},
                    },
                    {
                        "nodeId": "worker",
                        "owner": "agent:acme:pac-node:kanban",
                        "briefRef": "r#worker",
                        "kind": "actor",
                        "flag": False,
                        "actorName": "run-worker",
                        "launchRef": "r#launch",
                    },
                    {
                        "nodeId": "deadline",
                        "owner": "agent:acme:pac-node:kanban",
                        "briefRef": "r#deadline",
                        "kind": "clock",
                        "deadlineMs": 1_800_000_060_000,
                        "guardedByNodeId": "own",
                        "flag": False,
                    },
                ],
                "edges": [{"from": "own", "to": "worker", "kind": "forward"}],
            },
        ),
        (
            "pac.graph.close",
            sample_graph(active=False, closed=True),
        ),
        (
            "pac.graph.close",
            {**sample_graph(active=True, closed=True), "operationKey": "op-active"},
        ),
        (
            "pac.actor.stop",
            {
                "ok": True,
                "graphId": "graph-1",
                "actorName": "run-worker",
                "desired": "down",
            },
        ),
    ],
    ids=[
        "activate-rich-graph",
        "close-never-activated",
        "close-active-graph",
        "actor-stop",
    ],
)
def test_graph_and_actor_result_variants_survive(
    method: str, result: dict[str, Any]
) -> None:
    app = ProxyApp(result=result)
    assert METHOD_REGISTRY.invoke(app, method, params_for(method)) == result


@pytest.mark.parametrize("method", PAC_CONTROL_METHODS)
def test_undeclared_result_is_refused_without_marker_leak(method: str) -> None:
    marker = "injected-pac-result-marker"
    app = ProxyApp(result={**result_for(method), "unexpected": marker})
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))
    assert caught.value.code == ipc_errors.DAEMON_ERROR
    assert marker not in str(caught.value)


def test_legacy_pac_write_branch_retires_while_stats_and_survivors_remain() -> None:
    source = inspect.getsource(ipc_router._IpcDispatchMixin.handle)
    assert "self._ipc_pac_write(" not in source
    for method in PAC_CONTROL_METHODS:
        assert method in ipc_router._IPC_STATS_METHODS
    assert 'if method == "down":' in source
    assert 'if method == "worker.channel.request":' in source


def test_unknown_pac_name_remains_method_not_found() -> None:
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(ProxyApp(), "pac.bogus", {})
    assert caught.value.code == ipc_errors.METHOD_NOT_FOUND
