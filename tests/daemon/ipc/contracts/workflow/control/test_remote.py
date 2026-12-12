"""Remote-current declarations against the real remote-workflow producer."""

import json

import pytest
import yaml

from mobe.core.domain.pac.contracts import bindings
from mobe.kernel.impl.manysys.ipc import local_ipc_backend
from tests.kernel.ipc.local_ipc.memory_backend import MemoryPipeBackend
from tests.daemon.pac.contracts.test_pac_remote_authority_seam import _AuthorityDaemon

from mobe.core.app.application.workflows import _WorkflowSurfaceMixin
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.identity import PacError
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.pac.workflows.delivery.test_pac_remote_workflow import (
    dispatch,
    pair as pair,
)


class RemoteApplication(_WorkflowSurfaceMixin):
    def __init__(self, remote):
        self._remote_workflow = remote


class RemoteStartApplication(_WorkflowSurfaceMixin):
    def __init__(self, origin):
        self.owner = origin.owner
        self.node_id = origin.node_id
        self.agents = origin.agents
        self._log = origin._log
        self._workflow_service = origin._workflow_service
        self._remote_workflow = origin.remote

    def _workflow_caller(self, _params):
        return "user:test"

    def _workflow_creator(self, source, graph_id=None):
        del graph_id
        return source

    def _validate_input_alias(self, target, **_kwargs):
        return target


@pytest.mark.parametrize("registered", [False, True], ids=["producer", "registry"])
def test_workflow_start_preserves_remote_peer_not_owner(pair, registered, monkeypatch):
    origin, executor, _mesh = pair
    app = RemoteStartApplication(origin)
    monkeypatch.setattr(origin._workflow_service, "admit", app._workflow_admit)
    monkeypatch.setattr(executor, "node_id", "other-node")
    raw = yaml.safe_dump(
        {
            "version": 2,
            "name": "remote-not-owner",
            "nodes": [
                {
                    "id": "work",
                    "owner": "agent:test:executor:borrowed",
                    "task": "work",
                    "timeout": "5m",
                }
            ],
        }
    )
    params = {"yaml": raw}
    with pytest.raises(DaemonRequestError) as caught:
        if registered:
            METHOD_REGISTRY.invoke(app, "workflow.start", params)
        else:
            app._ipc_workflow_start(params)
    assert (caught.value.code, caught.value.data) == ("WORKFLOW_NOT_OWNER", None)


@pytest.mark.parametrize("registered", [False, True], ids=["producer", "registry"])
def test_remote_current_true_and_false_are_preserved(pair, registered, monkeypatch):
    import mobe.core.domain.messaging.dispatch.remote as remote_module

    _origin, executor, _mesh = pair
    _graph, grant = dispatch(pair)
    app = RemoteApplication(executor.remote)

    def current(message_id):
        params = {"messageId": message_id}
        if registered:
            return METHOD_REGISTRY.invoke(app, "workflow.remote.current", params)
        return app._ipc_workflow_remote_current(params)

    assert current(grant["messageId"])["current"] is True
    assert current("unknown-message") == {"current": True}
    monkeypatch.setattr(remote_module, "time_ns", lambda: (grant["deadlineMs"] + 1) * 1_000_000)
    assert current(grant["messageId"]) == {"current": False}


@pytest.mark.parametrize("registered", [False, True], ids=["producer", "registry"])
def test_remote_current_preserves_authorization_refusal(pair, registered, monkeypatch):
    origin, executor, _mesh = pair
    _graph, grant = dispatch(pair)
    invalid_grant = {**grant, "capability": "invalid"}
    monkeypatch.setattr(executor.remote, "_lookup", lambda **_facts: invalid_grant)
    app = RemoteApplication(executor.remote)

    with pytest.raises(PacError) as direct:
        origin.remote.current(invalid_grant)
    with pytest.raises(PacError) as wire:
        executor.remote.delivery_current(grant["messageId"])
    assert (direct.value.code, direct.value.data) == (ipc_errors.CALLER_NOT_AUTHORIZED, None)
    assert (wire.value.code, wire.value.data) == (direct.value.code, direct.value.data)

    params = {"messageId": grant["messageId"]}
    with pytest.raises(DaemonRequestError) as caught:
        if registered:
            METHOD_REGISTRY.invoke(app, "workflow.remote.current", params)
        else:
            app._ipc_workflow_remote_current(params)
    assert (caught.value.code, caught.value.data) == (wire.value.code, None)


@pytest.mark.parametrize("method", ["workflow.complete", "workflow.fail"])
def test_remote_outcome_requires_its_own_receipt_keys(pair, monkeypatch, method):
    from tests.daemon.ipc.contracts.workflow.control.test_worker_outcomes import WorkflowApplication
    from tests.daemon.pac.workflows.delivery.test_pac_remote_workflow import params as outcome_params

    _origin, executor, _mesh = pair
    _graph, grant = dispatch(pair)
    app = WorkflowApplication(executor._workflow_service, grant["owner"], executor.remote)
    params = outcome_params(grant)
    accepted = METHOD_REGISTRY.invoke(app, method, params)
    assert accepted["returnState"] == "accepted"
    invalid_results = [
        {name: value for name, value in accepted.items() if name != "requestId"},
        {name: value for name, value in accepted.items() if name != "actingPrincipal"},
    ]
    if method == "workflow.complete":
        invalid_results.append({name: value for name, value in accepted.items() if name != "event"})
        invalid_results.append({**accepted, "returnState": "pending"})
    else:
        invalid_results.append({**accepted, "eventId": "unexpected"})

    for result in invalid_results:
        with monkeypatch.context() as patch:
            patch.setattr(app, "_ipc_workflow_complete_or_fail", lambda *_: result)
            with pytest.raises(DaemonRequestError) as rejected:
                METHOD_REGISTRY.invoke(app, method, params)
        assert rejected.value.code == ipc_errors.DAEMON_ERROR


class ProducerDaemon(_AuthorityDaemon):
    def __init__(self, endpoint, app, registered):
        self.app = app
        self.registered = registered
        super().__init__(endpoint)

    def _serve(self):
        self._listener.settimeout(0.1)
        while not self._stop.is_set():
            try:
                connection, _peer = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            try:
                data = bytearray()
                while b"\n" not in data:
                    chunk = connection.recv(65536)
                    if not chunk:
                        break
                    data.extend(chunk)
                frame = json.loads(data.partition(b"\n")[0])
                self.frames.append(frame)
                try:
                    if self.registered:
                        result = METHOD_REGISTRY.invoke(self.app, frame["method"], frame["params"])
                    else:
                        result = self.app._ipc_workflow_remote_current(frame["params"])
                    response = {"version": 1, "id": frame["id"], "result": result}
                except Exception as error:
                    response = {"version": 1, "id": frame["id"], "error": {"code": getattr(error, "code", "DAEMON_ERROR")}}
                connection.sendall(json.dumps(response).encode() + b"\n")
            finally:
                connection.close()


@pytest.mark.parametrize("registered", [False, True], ids=["producer", "registry"])
def test_native_consumer_round_trips_actual_unexpired_grant(pair, tmp_path, registered):
    _origin, executor, _mesh = pair
    _graph, grant = dispatch(pair)
    app = RemoteApplication(executor.remote)
    bound = {"message_id": grant["messageId"], "deadline_ms": grant["deadlineMs"]}
    with local_ipc_backend(MemoryPipeBackend()):
        daemon = ProducerDaemon(tmp_path / "daemon.sock", app, registered)
        try:
            assert bindings.remote_current(tmp_path, bound) is True
        finally:
            daemon.close()
    assert daemon.frames[0]["method"] == "workflow.remote.current"
    assert daemon.frames[0]["params"] == {"messageId": grant["messageId"]}
