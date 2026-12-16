"""Counterpart RED tests for ``ps`` catalog registration and legacy branch retirement."""

from __future__ import annotations

import copy
import inspect
import json
import threading
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from mobe.core.app.hooks.service import DaemonHookService
from mobe.core.edge.api.ipc import router as ipc_router
from mobe.core.edge.api.request_catalog import (
    METHOD_REGISTRY,
    MIGRATED_METHODS,
    daemon_catalog,
    daemon_openapi,
)
from mobe.core.edge.api.request_catalog.migration import ROUTER_ONLY_METHODS
from mobe.kernel import DaemonRequestError, HookBus, HookEvent, ipc_errors

from .support import (
    ProxyPsApp,
    base_application,
    close_application,
    ipc_response,
    rich_application,
)

ROOT = Path(__file__).resolve().parents[6]


class _WithoutPs:
    def __init__(self, registry: Any) -> None:
        self._registry = registry

    def __contains__(self, name: object) -> bool:
        return name != "ps" and name in self._registry

    def invoke(self, *args: Any, **kwargs: Any) -> Any:
        return self._registry.invoke(*args, **kwargs)


class _GuardHost(ipc_router._IpcDispatchMixin):
    def __init__(self) -> None:
        self._restore_done = threading.Event()
        self._restore_done.set()
        self._inbox = self._harnesses = self._presence = object()

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"legacy handler unexpectedly reached: {name}")


def _ps_binding():
    binding = METHOD_REGISTRY.get("ps")
    assert binding is not None, "ps must be registered in METHOD_REGISTRY"
    return binding


def test_ps_is_registered_migrated_and_retired_from_legacy_ledgers() -> None:
    assert "ps" in METHOD_REGISTRY
    assert "ps" in MIGRATED_METHODS
    assert "ps" not in ROUTER_ONLY_METHODS

    legacy_baseline = json.loads(
        (ROOT / "scripts/ci/legacy-method-baseline.json").read_text(encoding="utf-8")
    )
    assert "ps" not in legacy_baseline["methods"]

    architecture_baseline = json.loads(
        (ROOT / "scripts/ci/daemon-request-architecture-baseline.json").read_text(
            encoding="utf-8"
        )
    )
    undeclared_ps = [
        row
        for row in architecture_baseline["findings"]
        if row["kind"] == "undeclared-method" and str(row["subject"]).endswith(":ps")
    ]
    assert undeclared_ps == []


def test_ps_spec_is_ipc_only_handler_owned_with_open_composite_result() -> None:
    spec = _ps_binding().spec
    assert spec.name == "ps"
    assert spec.mode == "unary"
    assert spec.mutates is False
    assert spec.retry == "safe"
    assert spec.http_exposed is False
    assert spec.http_binding is None
    assert spec.ipc_param_validation == "handler"
    assert spec.confirmation == "none"
    assert "local-operator" in spec.audience
    assert "bound-agent" not in spec.audience
    assert "peer-node" not in spec.audience
    if spec.idempotency is not None:
        assert spec.idempotency.mode == "safe"

    declared_errors = {error.code for error in spec.errors}
    assert ipc_errors.INVALID_ARGUMENT in declared_errors
    assert "HTTP_NOT_READY" not in declared_errors

    assert spec.params_schema["type"] == "object"
    assert {"refresh", "refreshTailnetStatus", "refreshOperationId"} <= set(
        spec.params_schema.get("properties", {})
    )
    assert spec.params_schema.get("additionalProperties") is not False

    assert spec.result_schema["type"] == "object"
    assert spec.result_schema.get("additionalProperties") is not False
    agent_row = spec.result_schema["properties"]["agents"]["items"]
    assert agent_row.get("additionalProperties") is not False
    assert {"hosted", "hostedBy"}.isdisjoint(agent_row["properties"])
    assert {"hosted", "hostedBy"}.isdisjoint(agent_row["required"])

    catalog_entries = {entry["name"]: entry for entry in daemon_catalog()["methods"]}
    assert "ps" in catalog_entries
    assert catalog_entries["ps"]["httpExposed"] is False

    openapi_doc = daemon_openapi()
    assert not any(
        "/ps" in path and path.endswith("/ps") for path in openapi_doc.get("paths", {})
    )


@pytest.mark.parametrize(
    ("params", "schema_typed"),
    [
        ({}, True),
        ({"refresh": True}, True),
        ({"refreshTailnetStatus": True}, True),
        ({"refreshOperationId": "status-refresh:example"}, True),
        ({"refresh": "yes", "refreshTailnetStatus": 1, "refreshOperationId": 42}, False),
        ({"legacyExtension": {"any": [None, True, 3, "value"]}}, True),
    ],
)
def test_ps_registry_delegates_copied_open_params_and_accepts_extended_results(
    tmp_path: Path, params: dict[str, Any], schema_typed: bool
) -> None:
    spec = _ps_binding().spec
    if schema_typed:
        assert Draft202012Validator(spec.params_schema).is_valid(params)

    real_app = rich_application(tmp_path)
    try:
        real_result = real_app._ipc_ps(dict(params))
    finally:
        close_application(real_app)

    extended = copy.deepcopy(real_result)
    extended["futureProjection"] = {"nested": [None, True, 3, "ok"]}
    extended["daemon"]["futureMetric"] = 1

    for variant in (real_result, extended):
        proxy = ProxyPsApp(result=variant)
        actual = METHOD_REGISTRY.invoke(
            proxy, "ps", params, trusted_message_origin="ipc"
        )
        assert actual == variant
        assert proxy.calls == [params]
        assert proxy.calls[0] is not params


@pytest.mark.parametrize("shut", [False, True])
def test_ps_registry_accepts_real_hook_lane(tmp_path: Path, actor_host, shut: bool) -> None:
    class Observer:
        def observe(self, event: HookEvent) -> None:
            raise AssertionError(f"unexpected event: {event}")

    app = base_application(tmp_path)
    bus = HookBus(actor_host=actor_host)
    app._hook_bus = bus
    try:
        bus.register("status-test", Observer(), ["turn.completed"])
        app._daemon_hooks = DaemonHookService(
            bus=bus,
            config_path_for_agent=lambda _actor: tmp_path / "hooks.json",
            consumers={},
            handler_notifier=lambda *_args, **_kwargs: None,
        )
        if shut:
            assert bus.close()

        result = METHOD_REGISTRY.invoke(app, "ps", {})
        [lane] = result["daemon"]["hooks"]
        assert lane["name"] == "status-test"
        assert lane["shut"] is shut
    finally:
        close_application(app)


def test_ps_registry_preserves_wire_output_and_errors_and_rejects_malformed_result(
    tmp_path: Path,
) -> None:
    app = base_application(tmp_path)
    try:
        expected = app._ipc_ps({})
        actual = METHOD_REGISTRY.invoke(app, "ps", {}, trusted_message_origin="ipc")
        assert actual["daemon"]["nodeId"] == expected["daemon"]["nodeId"]
        assert set(actual) == set(expected)

        wire_ok = ipc_response(app, "ps", {"refreshTailnetStatus": True})
        assert "error" not in wire_ok
        assert wire_ok["result"]["refresh"]["reason"] == "TAILNET_STATUS_PRODUCER_UNAVAILABLE"

        app._restore_done.clear()
        wire_restoring = ipc_response(app, "ps", {})
        assert wire_restoring["error"]["code"] == ipc_errors.DAEMON_RESTORING
        app._restore_done.set()

        with pytest.raises(DaemonRequestError) as non_object:
            METHOD_REGISTRY.invoke(app, "ps", "not-an-object")  # type: ignore[arg-type]
        assert non_object.value.code == ipc_errors.INVALID_ARGUMENT
    finally:
        close_application(app)

    undeclared_proxy = ProxyPsApp(
        error=DaemonRequestError("SYNTHETIC_UNDECLARED_PS_ERROR", "undeclared")
    )
    with pytest.raises(DaemonRequestError) as folded:
        METHOD_REGISTRY.invoke(undeclared_proxy, "ps", {})
    assert folded.value.code == ipc_errors.DAEMON_ERROR

    marker = "injected-ps-result-marker-9c2a"
    for malformed in ([marker], {"daemon": marker}):
        bad_proxy = ProxyPsApp(result=malformed)
        with pytest.raises(DaemonRequestError) as rejected:
            METHOD_REGISTRY.invoke(bad_proxy, "ps", {})
        assert rejected.value.code == ipc_errors.DAEMON_ERROR
        assert marker not in str(rejected.value)


def test_ps_legacy_router_branch_retires_while_stats_and_survivors_remain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = inspect.getsource(ipc_router._IpcDispatchMixin.handle)
    assert 'if method == "ps":' not in source
    assert "ps" in ipc_router._IPC_STATS_METHODS

    registry = ipc_router.METHOD_REGISTRY
    assert "ps" in registry
    assert "ps" in MIGRATED_METHODS
    monkeypatch.setattr(ipc_router, "METHOD_REGISTRY", _WithoutPs(registry))
    with pytest.raises(DaemonRequestError) as caught:
        _GuardHost().handle("ps", {}, _trusted_message_origin="ipc")
    assert caught.value.code == ipc_errors.METHOD_NOT_FOUND
