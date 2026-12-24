"""The two names of the page entry are no methods for any other caller.

The phone's refusal is in ``tests/daemon/mobile/test_wire_admission.py``.  A complete
handshake on the local socket is what a window is, so it is not refused: the socket
admits only the same user, and the names it opens are the page's own list.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator

import pytest

from mobe.core.edge.api import invoke_member_report
from mobe.kernel import (
    DaemonRequestError, RequestPortError, WorkerBinding, bound_request, daemon_request_declarations, daemon_request_once,
)
from mobe.kernel.impl.contracts.channels.worker_channel import WorkerChannelError
from tests.daemon.application.transport.resilience.support import _IdleRuntime
from tests.kernel.actors.identity.support import PI_WORKER, application
from tests.support.runtime._owned_applications import owned_applications as owned_applications

NAMES = ("page.open", "page.methods")


@pytest.fixture
def daemon(tmp_path, monkeypatch) -> Iterator:
    app = application(tmp_path, providers=(PI_WORKER,))
    monkeypatch.setattr(app, "_start_maintenance_scheduler", lambda: None)
    app._runtime = _IdleRuntime()
    app._start_server()
    thread = threading.Thread(target=app._serve, daemon=True)
    thread.start()
    try:
        yield app
    finally:
        app.stop_event.set()
        app._server.close()
        if app._accept_reserve_fd is not None:
            os.close(app._accept_reserve_fd)
            app._accept_reserve_fd = None
        thread.join(timeout=5)
        assert not thread.is_alive()
        app._close_ipc_clients()
        for owner in (app._ipc_request_owner, app._dispatch_diagnostics):
            if owner is not None:
                owner.close(1.0)


@pytest.mark.parametrize(("name", "code"), [("page.open", "INVALID_ARGUMENT"), ("page.methods", "METHOD_NOT_FOUND")])
def test_the_command_line_client_is_refused(daemon, name: str, code: str) -> None:
    assert daemon_request_once("agent.list", {}, socket_path=daemon.socket_path, timeout=10)
    with pytest.raises(RequestPortError) as refused:
        daemon_request_once(name, {}, socket_path=daemon.socket_path, timeout=10)
    assert refused.value.code == code
    assert not daemon._page_table()._sessions


@pytest.mark.parametrize("name", NAMES)
def test_the_ordinary_dispatch_and_the_catalog_do_not_know_the_name(daemon, name: str) -> None:
    with pytest.raises(DaemonRequestError) as refused:
        daemon.handle(name, {})
    assert refused.value.code == "METHOD_NOT_FOUND"
    assert name not in {entry["name"] for entry in daemon_request_declarations()}


@pytest.mark.parametrize("name", NAMES)
def test_an_agent_is_refused(name: str) -> None:
    binding = WorkerBinding("agent:op:node-1:worker", "session-1", "epoch-1")
    with pytest.raises(WorkerChannelError) as worker:
        bound_request({"version": 1, "id": "1", "method": name, "params": {}}, binding)
    assert worker.value.code == "METHOD_NOT_FOUND"
    with pytest.raises(DaemonRequestError) as member:
        invoke_member_report(object(), name, {})
    assert member.value.code == "METHOD_NOT_FOUND"
