"""Serving workflow methods reach the real wire boundary through the registry."""

from threading import Event
from traceback import walk_tb
from types import FunctionType, SimpleNamespace

import pytest

from mobe.core.app.application.workflows import _WorkflowSurfaceMixin
from mobe.core.domain.messaging.dispatch.remote import RemoteWire, RemoteWorkflow
from mobe.core.edge.api.ipc.router import _IpcDispatchMixin
from mobe.core.edge.api.ipc.server import _IpcServerMixin
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.edge.api.request_catalog.registry import MethodRegistry
from mobe.kernel import canonical_user_uri
from tests.support.network_owner_context import FunctionPoint, OwnerContextTracer, OwnerNetworkViolation


class _InMemoryRemote(RemoteWorkflow):
    def __init__(self, grant):
        self.grant = grant
        self.wire = RemoteWire.__new__(RemoteWire)

    def _lookup(self, **filters):
        if self.grant is not None and all(self.grant[key] == value for key, value in filters.items()):
            return self.grant
        return None


class _ServingApplication(_IpcServerMixin, _IpcDispatchMixin, _WorkflowSurfaceMixin):
    def __init__(self, remote):
        self._ipc_request_owner = None
        self._ipc_stats = SimpleNamespace(enabled=False)
        self._restore_done = Event()
        self._restore_done.set()
        self._inbox = self._harnesses = self._presence = object()
        self._remote_workflow = remote
        self.owner = "test-owner"


def _tracer() -> OwnerContextTracer:
    return OwnerContextTracer(
        owners=(FunctionPoint.from_callable("ipc_request", _IpcServerMixin._timed_handle),),
        boundaries=(FunctionPoint.from_callable("workflow_remote", RemoteWire.call),),
    )


@pytest.mark.parametrize(
    ("method", "params", "producer", "wire_method"),
    [
        ("workflow.remote.current", {"messageId": "message"}, "_ipc_workflow_remote_current", "current"),
        ("workflow.expansion.plan", {"graphId": "graph", "nodeId": "slot", "yaml": "name: child"},
         "_ipc_workflow_expansion_plan", "expansion_preview"),
    ],
)
def test_serving_workflow_reaches_wire_via_registered_callback(method, params, producer, wire_method):
    grant = {"message_id": "message", "graph_id": "graph", "actor": canonical_user_uri("test-owner"),
             "deadlineMs": 10**15, "features": ["pac-expansion-v1"], "origin": "remote"}
    app = _ServingApplication(_InMemoryRemote(grant))
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None and isinstance(binding.handler, FunctionType)

    with _tracer().installed(), pytest.raises(OwnerNetworkViolation, match="ipc_request.*workflow_remote") as caught:
        app._timed_handle(method, {**params, "actor": grant["actor"]})

    codes = [frame.f_code for frame, _ in walk_tb(caught.value.__traceback__)]
    chain = [
        _IpcServerMixin._timed_handle.__code__, _IpcDispatchMixin.handle.__code__, MethodRegistry.invoke.__code__,
        binding.handler.__code__, getattr(_WorkflowSurfaceMixin, producer).__code__,
    ]
    start = codes.index(chain[0])
    assert codes[start:start + len(chain)] == chain
    wire = next(frame for frame, _ in walk_tb(caught.value.__traceback__) if frame.f_code is RemoteWire.call.__code__)
    assert wire.f_locals["method"] == wire_method


@pytest.mark.parametrize(("grant", "expected"), [(None, True), ({"message_id": "message", "deadlineMs": 0}, False)])
def test_remote_current_without_live_grant_does_not_reach_wire(grant, expected):
    app = _ServingApplication(_InMemoryRemote(grant))
    with _tracer().installed():
        assert app._timed_handle("workflow.remote.current", {"messageId": "message"}) == {"current": expected}
