"""``user.provider.login.status`` with ``waitSeconds``: declared, bounded, IPC only.

The parameter is optional, at most 900 and forbidden on the HTTP projection.  The
IPC server relaxes its deadline to ``waitSeconds + 15`` for it, as for
``auth.operation.get``, and runs it under a request cancellation so a client that
disconnects ends the daemon's wait.
"""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

from mobe.core.edge.api.ipc import server as ipc_server
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, current_request_cancellation, ipc_errors
from tests.daemon.ipc.owner_topology.support import local_operator_admitted as local_operator_admitted

METHOD = "user.provider.login.status"


class StatusSpy:
    def __init__(self) -> None:
        self.calls: list[tuple[str, float]] = []

    def status(self, operation_id: str, wait_seconds: float = 0) -> dict[str, str]:
        self.calls.append((operation_id, wait_seconds))
        return {"operationId": operation_id, "state": "waiting"}


def invoke(params: dict) -> tuple[StatusSpy, dict]:
    spy = StatusSpy()
    result = METHOD_REGISTRY.invoke(
        SimpleNamespace(provider_accounts=spy), METHOD, params, trusted_message_origin="ipc"
    )
    return spy, result


def test_wait_seconds_reaches_the_accounts_wait() -> None:
    spy, result = invoke({"operationId": "flow1", "waitSeconds": 900})

    assert spy.calls == [("flow1", 900)]
    assert result == {"operationId": "flow1", "state": "waiting"}


def test_without_wait_seconds_the_read_does_not_wait() -> None:
    spy, _ = invoke({"operationId": "flow1"})

    assert spy.calls == [("flow1", 0)]


@pytest.mark.parametrize("seconds", [-1, 901, True, "30"])
def test_wait_seconds_out_of_range_is_refused(seconds: object) -> None:
    with pytest.raises(DaemonRequestError) as caught:
        invoke({"operationId": "flow1", "waitSeconds": seconds})

    assert caught.value.code == ipc_errors.INVALID_ARGUMENT


def test_wait_seconds_is_forbidden_on_http_and_names_its_three_answers() -> None:
    declaration = METHOD_REGISTRY.get(METHOD).spec.params_schema["properties"]["waitSeconds"]

    assert declaration["x-mobe-http-forbidden"] is True
    assert declaration["maximum"] == 900
    description = declaration["description"]
    for condition in ("terminal", "verificationUrl", "userCode", "runs out"):
        assert condition in description


def _dispatch(method: str, params: dict) -> tuple[float, object]:
    seen: dict[str, object] = {}

    class Server(ipc_server._IpcServerMixin):
        def __init__(self) -> None:
            self._ipc_peer = threading.local()

        def _response(self, line: bytes):
            del line
            seen["cancellation"] = current_request_cancellation()
            return {"version": 1, "id": "1", "result": {}}

    class Connection:
        def peer_disconnected(self) -> bool:
            return False

    timeouts: list[float] = []
    ready = threading.Event()

    class Event:
        def wait(self, timeout: float | None = None) -> bool:
            if timeout is not None:
                timeouts.append(timeout)
            return ready.wait(5)

        def set(self) -> None:
            ready.set()

    class Result:
        def __init__(self) -> None:
            self.ready = Event()
            self.response = None
            self.error = None

    original = ipc_server._IpcRequestResult
    ipc_server._IpcRequestResult = Result
    try:
        line = json.dumps({"version": 1, "id": "1", "method": method, "params": params}).encode()
        assert Server()._dispatch_ipc_response(
            Connection(), line, request_id="1", method=method, peer_pid=1
        ) is not None
    finally:
        ipc_server._IpcRequestResult = original
    return timeouts[0], seen["cancellation"]


@pytest.fixture(autouse=True)
def _long_poll_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ipc_server, "_IPC_CLIENT_POLL_INTERVAL", 1000.0)


def test_ipc_deadline_is_relaxed_for_a_parked_status_read() -> None:
    assert _dispatch(METHOD, {"operationId": "flow1", "waitSeconds": 900})[0] == pytest.approx(915.0)
    assert _dispatch(METHOD, {"operationId": "flow1", "waitSeconds": 20})[0] == pytest.approx(35.0)
    assert _dispatch(METHOD, {"operationId": "flow1"})[0] == pytest.approx(ipc_server._IPC_REQUEST_TIMEOUT)
    assert _dispatch(METHOD, {"operationId": "flow1", "waitSeconds": 901})[0] == pytest.approx(
        ipc_server._IPC_REQUEST_TIMEOUT
    )


def test_a_status_read_runs_under_a_request_cancellation() -> None:
    assert _dispatch(METHOD, {"operationId": "flow1", "waitSeconds": 20})[1] is not None
    assert _dispatch("user.provider.list", {})[1] is None
