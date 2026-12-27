"""Loopback HTTP and real AF_UNIX streams use the public method registry.

The startup catalog handshake is synthetic; model operations cross real sockets.
No production daemon, model endpoint, credential or runtime process is involved.

Every call waits for its answer. Each binding write opens and closes its own
SQLite connection, which flushes to disk, so one call can take many seconds on a
slow disk. HANG_SECONDS only stops a call that never answers; it then prints the
stack of every thread, which tells a held lock from a slow disk (#2653).

The request budget and the daemon's IPC limit are set past HANG_SECONDS. The 5 s
for reading a request body stays; the body is in memory here. These methods
declare no limit of their own. This test never measured speed, so a call that
becomes slower does not fail it.

The threads a call started are waited for in a fixture, before the patches are
undone and also after a failure, which it reports beside that failure.
"""

from dataclasses import replace
import json
import socket
import threading
from types import SimpleNamespace

import pytest

from mobe.core.edge.api.ipc import server as ipc_server
from mobe.core.edge.api.ipc.server import _IpcServerMixin
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, LocalIpcStream, daemon_request_once
from mobe.gui.request.request_http.server import RequestHttpServer
from tests.support.frozen_waits import FROZEN_CREDIT, wait_unfrozen
from tests.shell.request_http.test_server import _config, _entries, _fake, _http
from .test_service import configured as configured, app as app, params
from .test_service import _isolated_environment as _isolated_environment

HANG_SECONDS = 60.0
PAST_HANG = 2 * (HANG_SECONDS + FROZEN_CREDIT)


@pytest.fixture
def threads(configured, monkeypatch):
    started = []
    yield started
    wait_unfrozen(lambda: not any(thread.is_alive() for thread in started),
                  timeout=HANG_SECONDS, description="every call and connection to end")


def _answer(what, call, threads):
    """Run one call on its own thread and wait until it has answered."""
    outcome, done = [], threading.Event()

    def run():
        try:
            outcome.append((call(), None))
        except BaseException as error:
            outcome.append((None, error))
        finally:
            done.set()

    thread = threading.Thread(target=run, name=f"call-{what}", daemon=True)
    threads.append(thread)
    thread.start()
    wait_unfrozen(done.is_set, timeout=HANG_SECONDS, description=f"the answer to {what}")
    value, error = outcome[0]
    if error is not None:
        raise error
    return value


def test_model_methods_cross_http_ipc_with_exact_errors_and_no_runtime(configured, threads, tmp_path, monkeypatch):
    from mobe.kernel.impl.ipc import client
    from mobe.core.runtime.agent.desired_state.bindings.store import ModelBindingStore

    app, _, _, _, cell = configured
    calls = []
    owner = _IpcServerMixin()
    owner._ipc_peer = threading.local()

    def update(cell_id, **kwargs):
        nonlocal cell
        assert kwargs["expect_revision"] == cell.revision
        cell = replace(cell, params=kwargs["params"], revision=cell.revision + 1)
        return cell

    app._cell_runtime = SimpleNamespace(
        lookup=lambda _: cell, update=update, health=lambda: SimpleNamespace(source_stale=False),
        identity=SimpleNamespace(authority=cell.authority),
    )

    def dispatch(sock):
        stream = LocalIpcStream(sock)
        try:
            data = bytearray()
            while not data.endswith(b"\n"):
                chunk = stream.recv(65536)
                if not chunk:
                    return
                data.extend(chunk)
            request = json.loads(data)
            calls.append(request["method"])

            def handle():
                envelope = {"version": 1, "id": request["id"]}
                try:
                    envelope["result"] = METHOD_REGISTRY.invoke(
                        app, request["method"], request["params"], trusted_message_origin="ipc")
                except DaemonRequestError as error:
                    envelope["error"] = {"code": error.code, "message": str(error), "data": error.data}
                return envelope

            response = owner._dispatch_ipc_response(
                stream, bytes(data), request_id=request["id"], method=request["method"],
                peer_pid=None, handler=handle,
            )
            if response is not None:
                stream.sendall(json.dumps(response).encode() + b"\n")
        finally:
            stream.close()

    def connect(*_args, **_kwargs):
        server_side, client_side = socket.socketpair()
        thread = threading.Thread(target=dispatch, args=(server_side,), daemon=True)
        threads.append(thread)
        thread.start()
        return LocalIpcStream(client_side)

    monkeypatch.setattr(client, "_connect_daemon_socket", connect)
    monkeypatch.setattr(ipc_server, "_IPC_REQUEST_TIMEOUT", PAST_HANG)
    handshake, _ = _fake(_entries())

    def request_once(method, params, **kwargs):
        if not method.startswith("agent.model."):
            return handshake(method, params, **kwargs)
        return daemon_request_once(method, params, **kwargs)

    config = _config(tmp_path)
    config = replace(config, budgets=replace(config.budgets, request_timeout=PAST_HANG))
    server = RequestHttpServer(config, request_once=request_once)
    server.start()

    def call(method, body, authenticated=True):
        status, _, raw = _answer(method, lambda: _http(
            server, "POST", "/daemon/request/agent.model." + method,
            token=server.token if authenticated else None, body=body, timeout=PAST_HANG), threads)
        return status, json.loads(raw)

    try:
        request = params(configured)
        assert call("configure", request, authenticated=False)[0] == 401
        assert calls == []
        status, result = call("configure", request)
        assert status == 200, result
        assert result["result"]["binding"]["configuration"]["model"] == "qwen3.7-flash"
        assert result["result"]["runtime"] == "not-verified"
        status, result = call("status", {"name": "worker"})
        assert status == 200 and result["result"]["cell"]["intentMatches"]
        status, result = call("configure", {**request, "operationId": "stale"})
        assert status == 409 and result["dispatch"] == "dispatched"
        assert result["data"] == {"phase": "bind", "reason": "revision-mismatch"}
        request = {**request, "operationId": "pending", "expectedBindingRevision": 2,
                   "expectedCellRevision": cell.revision}
        request["configuration"] = {**request["configuration"], "model": "hy4-flash"}
        monkeypatch.setattr(ModelBindingStore, "finalize", lambda *a: (_ for _ in ()).throw(OSError()))
        status, result = call("configure", request)
        assert status == 409 and result["code"] == "MODEL_CONFIGURATION_INCOMPLETE"
        status, result = call("status", {"name": "worker"})
        assert status == 200 and result["result"]["operation"]["phase"] == "prepared"
        app._agent_registry.revoke_secret_grant("worker", "model")
        status, result = call("cancel", {"name": "worker", "operationId": "pending",
                                          "expectedBindingRevision": 2})
        assert status == 200 and result["result"]["operation"]["phase"] == "cancelled"
        assert result["result"]["binding"]["bindingRevision"] == 2
        assert result["result"]["cell"]["intentMatches"] is True
        status, result = call("configure", {**request, "operationId": "revoked",
                                              "expectedCellRevision": cell.revision})
        assert status == 403 and result["code"] == "MODEL_AUTH_UNAVAILABLE"
        assert app.desired_state.load().harnesses == ()
        assert "synthetic-bound-key" not in json.dumps(result)
        assert calls.count("agent.model.configure") == 4
    finally:
        server.shutdown()
