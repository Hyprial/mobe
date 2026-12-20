"""Registered structural negatives reproduce request error data."""

import threading
from types import SimpleNamespace

import pytest

from mobe.core.app.application.workflows import _WorkflowSurfaceMixin
from mobe.core.app.application.actors.agents_admin.registry_ops import _AgentRegistryOpsMixin
from mobe.core.edge.api.ipc.params import _required_string
from mobe.core.edge.api.ipc.router import _IpcDispatchMixin
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY, daemon_openapi
from mobe.core.edge.services.service_connect import ServiceManager
from mobe.kernel import DaemonRequestError
from tests.support.application_port import FakeRoutinePort
from tests.daemon.ipc.owner_topology.support import local_operator_admitted as local_operator_admitted


CASES = [
    (entry["name"], case)
    for entry in daemon_openapi()["x-mobe-methods"]
    for case in entry.get("x-mobe-examples", [])
    if case["kind"] == "invalid-params"
]


class _ServiceApp:
    def __init__(self):
        self.manager = ServiceManager.__new__(ServiceManager)
        self.manager._admission_closed = threading.Event()
        self.manager._closed = False
        self.manager._lock = threading.RLock()

    def _handle_service_connect(self, method, params):
        return self.manager.handle(method, params)


class _RoutineApp(FakeRoutinePort, _WorkflowSurfaceMixin):
    owner = "owner"

    def routine_service_status(self, name):
        checked = _required_string(name, "name")
        pytest.fail(f"invalid name reached routine status: {checked!r}")

    def _pac_bound_caller(self, params):
        pytest.fail(f"unexpected routine caller: {params!r}")


class _IdentityApp(_IpcDispatchMixin):
    _ipc_peer = SimpleNamespace(pid=None)


class _DestroyApp(_IdentityApp):
    owner = "owner"
    epoch = "test-epoch"

    def _destroy_agent(self, *args, **kwargs):
        pytest.fail("invalid parameters reached Agent deletion")


class _OperatorSettingsApp:
    def _is_local_operator(self, params, origin):
        return origin == "ipc"

    @property
    def _autoupdate(self):
        pytest.fail("invalid parameters reached update settings")

    @property
    def daemon_proxy(self):
        pytest.fail("invalid parameters reached daemon proxy settings")


class _AgentApp(_AgentRegistryOpsMixin):
    def _resolve_agent_alias(self, name):
        pytest.fail(f"invalid name reached agent lookup: {name!r}")


def _handler_app(method):
    if method == "agent.resolve":
        return _AgentApp()
    if method in {"service.connect", "service.disconnect", "service.guide", "service.list"}:
        return _ServiceApp()
    if method in {"routine.pause", "routine.resume"}:
        return _RoutineApp()
    pytest.fail(f"handler-validated example needs a real admission context: {method}")


@pytest.mark.parametrize("method,case", CASES, ids=[f"{m}:{c['name']}" for m, c in CASES])
def test_invalid_examples_preserve_error_and_data_omission(method, case):
    binding = METHOD_REGISTRY.get(method)
    handler_validation = binding.spec.ipc_param_validation == "handler"
    needs_handler = handler_validation and isinstance(case["params"], dict)
    app = _handler_app(method) if needs_handler else object()
    if method in {"agent.destroy", "agent.destroy.preview", "agent.reset", "agent.reset.preview"}:
        app = _DestroyApp()
    if method in {"autoupdate.configure", "config.get", "daemon.proxy.get", "daemon.proxy.set", "daemon.proxy.test"}:
        app = _OperatorSettingsApp()
    with pytest.raises(DaemonRequestError) as raised:
        METHOD_REGISTRY.invoke(app, method, case["params"], trusted_message_origin="ipc")
    assert raised.value.code == case["error"]["code"]
    assert raised.value.data is None
    assert "data" not in case["error"]
    if needs_handler:
        assert str(raised.value) == case["error"]["message"]
