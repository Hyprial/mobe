"""The unified request path owns authorization effects and durable receipts."""

import time

import pytest

from mobe.core.edge.adapters.platform.lark.credentials.authorization import service as authorization
from mobe.kernel import DaemonRequestError
from tests.daemon.application.adapters.authorization.test_status import app as app_fixture
from tests.daemon.adapters.lark.identity.authorization.test_service import Registrar

app = app_fixture

CAPABILITIES = ["message-send", "receive-p2p", "receive-group-mention"]


@pytest.fixture
def registrar(monkeypatch):
    value = Registrar()
    monkeypatch.setattr(authorization, "AuthorizationEffect", value)
    return value


def begin(app, key="test-key"):
    return app.handle("adapter.authorization.begin", {"name": "demo", "capabilities": CAPABILITIES, "operationKey": key})


def test_request_begin_poll_cancel_keeps_one_worker(app, registrar):
    first = begin(app)
    registrar.auth.value = {"status": "awaiting_user", "verificationUrl": "https://accounts.feishu.cn/authorize?public=1", "expiresIn": 600}
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        result = app.handle("adapter.authorization.operation", {"operationId": first["operationId"]})
        if result["status"] == "awaiting_user":
            break
        time.sleep(.01)
    assert result["status"] == "awaiting_user"
    assert result["expiresAt"] > time.time() * 1000
    assert "operationKey" not in result
    assert begin(app)["operationId"] == first["operationId"]
    ended = app.handle("adapter.authorization.cancel", {"operationId": first["operationId"]})
    assert ended["status"] == "cancelled"
    assert registrar.auth.closed and len(registrar.jobs) == 1
    assert begin(app)["status"] == "cancelled"
    assert "synthetic-only" not in str(ended)


@pytest.mark.parametrize("method,params,origin,code", [
    ("begin", {"name": "absent", "capabilities": CAPABILITIES, "operationKey": "x"}, None, "ADAPTER_NOT_FOUND"),
    ("begin", {"name": "demo", "capabilities": ["chat-read"], "operationKey": "x"}, None, "INVALID_ARGUMENT"),
    ("begin", {"name": "demo", "capabilities": CAPABILITIES, "operationKey": "x", "actor": "forged"}, None, "INVALID_ARGUMENT"),
])
def test_admission_precedes_effect(app, registrar, method, params, origin, code):
    with pytest.raises(DaemonRequestError) as error:
        app.handle("adapter.authorization." + method, params, _trusted_message_origin=origin)
    assert error.value.code == code
    assert registrar.jobs == []


def test_daemon_close_reaps_pending_authorization(app, registrar):
    begin(app)
    deadline = time.monotonic() + 3
    while not registrar.jobs and time.monotonic() < deadline:
        time.sleep(.01)
    app._close()
    assert registrar.auth.closed


@pytest.mark.parametrize("method,params", [
    ("operation", {"operationId": "0" * 32}),
    ("operation", {"name": "demo"}),
    ("cancel", {"operationId": "0" * 32}),
])
def test_an_operation_nobody_recorded_is_not_found(app, registrar, method, params):
    with pytest.raises(DaemonRequestError) as error:
        app.handle("adapter.authorization." + method, params)
    assert error.value.code == "ADAPTER_OPERATION_NOT_FOUND"


@pytest.mark.parametrize("action", ["begin", "current", "cancel"])
def test_a_fault_inside_the_service_is_not_a_missing_operation(app, registrar, monkeypatch, action):
    started = None if action == "begin" else begin(app)

    def broken(*_args, **_kwargs):
        raise KeyError("appId")

    method = {"begin": "start", "current": "current_operation", "cancel": "cancel"}[action]
    monkeypatch.setattr(authorization.LarkAuthorizationService, method, broken)
    with pytest.raises(KeyError, match="appId"):
        if action == "begin":
            begin(app)
        elif action == "current":
            app.handle("adapter.authorization.operation", {"name": "demo"})
        else:
            app.handle("adapter.authorization.cancel", {"operationId": started["operationId"]})
