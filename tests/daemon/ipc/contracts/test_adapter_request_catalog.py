"""Adapter read methods keep their real daemon projections at the request boundary."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY, daemon_openapi
from mobe.kernel import DaemonRequestError, ipc_errors
from mobe.core.edge.adapters.platform.lark.contracts.lifecycle import ADAPTER_START_TIMEOUT
from mobe.gui.request.request_http.catalog import build_view
from mobe.core.edge.api.interface import daemon_catalog
from tests.support.application_port import FakeAdapterPort


ADAPTER = {
    "id": "adapter-1",
    "provider": "lark",
    "name": "lark-main",
    "status": "running",
    "online": True,
    "configured": True,
    "desired": True,
    "processRunning": True,
}


def test_adapter_reads_are_registered_for_local_operator_http() -> None:
    for name in ("adapter.list", "adapter.status"):
        binding = METHOD_REGISTRY.get(name)
        assert binding is not None
        assert binding.spec.http_exposed is True
        assert binding.spec.mutates is False
        assert binding.spec.retry == "safe"


def test_adapter_mock_cases_are_exported_from_the_same_method_specs() -> None:
    paths = daemon_openapi()["paths"]
    for name in ("adapter.list", "adapter.status"):
        assert paths[f"/daemon/request/{name}"]["post"]["x-mobe-examples"]


def test_adapter_list_uses_existing_projection_and_rejects_extra_params() -> None:
    class _App(FakeAdapterPort):
        def adapter_list(self) -> dict[str, object]:
            return {"ok": True, "adapters": [ADAPTER]}

    app = _App()
    assert METHOD_REGISTRY.invoke(app, "adapter.list", {}) == {
        "ok": True, "adapters": [ADAPTER]
    }
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, "adapter.list", {"actor": "forged"})
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT


def test_adapter_status_preserves_not_found_and_requires_name() -> None:
    class _App(FakeAdapterPort):
        def adapter_status(self, params: Mapping[str, object]) -> dict[str, object]:
            if params["name"] == "missing":
                raise DaemonRequestError(ipc_errors.ADAPTER_NOT_FOUND, "missing")
            return {"ok": True, "adapter": ADAPTER}

    app = _App()
    assert METHOD_REGISTRY.invoke(app, "adapter.status", {"name": "lark-main"}) == {
        "ok": True, "adapter": ADAPTER
    }
    with pytest.raises(DaemonRequestError) as missing:
        METHOD_REGISTRY.invoke(app, "adapter.status", {"name": "missing"})
    assert missing.value.code == ipc_errors.ADAPTER_NOT_FOUND
    with pytest.raises(DaemonRequestError) as invalid:
        METHOD_REGISTRY.invoke(app, "adapter.status", {})
    assert invalid.value.code == ipc_errors.INVALID_ARGUMENT


def test_adapter_lifecycle_writes_use_real_handlers_and_never_retry_http() -> None:
    calls: list[tuple[str, object]] = []

    class _App(FakeAdapterPort):
        def adapter_start(self, params: Mapping[str, object]) -> dict[str, object]:
            calls.append(("start", params))
            return {"ok": True, "changed": True, "adapter": ADAPTER}

        def adapter_stop(self, params: Mapping[str, object]) -> dict[str, object]:
            calls.append(("stop", params))
            return {"ok": True, "changed": True, "adapter": ADAPTER}

        def adapter_reload(self) -> dict[str, object]:
            calls.append(("reload", None))
            return {"ok": True, "added": [], "updated": [], "removed": [], "removedRunning": []}

    app = _App()
    for name, params in (("adapter.start", {"name": "lark-main"}),
                         ("adapter.stop", {"name": "lark-main"}),
                         ("adapter.reload", {})):
        binding = METHOD_REGISTRY.get(name)
        assert binding is not None
        assert binding.spec.http_exposed is True
        assert binding.spec.mutates is True
        assert binding.spec.retry == "never"
        assert binding.spec.audience == ("local-operator",)
        assert METHOD_REGISTRY.invoke(app, name, params)["ok"] is True
        assert f"/daemon/request/{name}" in daemon_openapi()["paths"]
    assert calls == [("start", {"name": "lark-main"}), ("stop", {"name": "lark-main"}), ("reload", None)]


def test_adapter_lifecycle_routes_are_admitted_by_h03() -> None:
    entries = [dict(row, declared=True, state="available", callable=True)
               for row in daemon_catalog()["methods"]]
    view = build_view(
        {"version": "test", "nodeId": "node", "owner": "owner", "epoch": "test", "phase": "serving"},
        {"schemaVersion": 1, "catalogVersion": "1", "epoch": "test", "packageVersion": "test", "methods": entries},
        socket_path="/tmp/adapter-contract.sock", local_entries=entries,
    )
    for name in ("adapter.start", "adapter.stop", "adapter.reload"):
        route = view.routes[name]
        assert route.mutates is True
        assert route.retry == "never"
        assert route.confirmation == "none"
        assert route.http_binding["identity"] == {"mode": "none", "param": None}


def test_detached_stop_keeps_existing_success_projection() -> None:
    result = {"ok": True, "changed": True,
              "adapter": {"name": "lark-main", "status": "stopped", "configured": False}}

    class _App(FakeAdapterPort):
        def adapter_stop(self, _params: Mapping[str, object]) -> dict[str, object]:
            return result

    app = _App()
    assert METHOD_REGISTRY.invoke(app, "adapter.stop", {"name": "lark-main"}) == result


def test_start_preserves_lifecycle_timeout_code() -> None:
    class _App(FakeAdapterPort):
        def adapter_start(self, _params: Mapping[str, object]) -> None:
            raise DaemonRequestError(ADAPTER_START_TIMEOUT, "start timed out")

    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(_App(), "adapter.start", {"name": "lark-main"})
    assert caught.value.code == ADAPTER_START_TIMEOUT


def test_retired_pin_methods_are_absent_from_registry_and_openapi() -> None:
    for name in ("adapter.pin", "adapter.pins", "adapter.unpin"):
        assert METHOD_REGISTRY.get(name) is None
        assert f"/daemon/request/{name}" not in daemon_openapi()["paths"]


@pytest.mark.parametrize("history", ["unknown", "checking", "restricted", "complete", "incomplete"])
def test_history_results_are_closed_and_optional_on_status_and_list(history):
    row = {**ADAPTER, "historyHealth": history}

    class _App(FakeAdapterPort):
        def adapter_list(self) -> dict[str, object]:
            return {"ok": True, "adapters": [row]}

        def adapter_status(self, params: Mapping[str, object]) -> dict[str, object]:
            return {"ok": True, "adapter": row}

    app = _App()
    assert METHOD_REGISTRY.invoke(app, "adapter.list", {})["adapters"] == [row]
    assert METHOD_REGISTRY.invoke(app, "adapter.status", {"name": row["name"]})["adapter"] == row
    row["historyHealth"] = "oc_private"
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, "adapter.list", {})
    assert caught.value.code == ipc_errors.DAEMON_ERROR
