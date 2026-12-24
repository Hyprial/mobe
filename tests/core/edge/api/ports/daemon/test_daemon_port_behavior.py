"""The daemon's absence and readiness results at the request boundary."""

from threading import Event
from types import SimpleNamespace

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.edge.api.interface import catalog_readiness
from mobe.core.edge.api.request_catalog.daemon.catalog import daemon_catalog_handler
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors


def _state(app, name):
    entries = daemon_catalog_handler(app, {})["methods"]
    method = next(entry for entry in entries if entry["name"] == name)
    return method["state"], method["callable"], method["reason"]


def test_live_catalog_facts_follow_restore_registration_and_teardown():
    app = DaemonApplication.__new__(DaemonApplication)
    app.epoch = "epoch-facts"
    app._restore_done = Event()
    app._inbox = None
    app._lark_client = None
    app._onboarding_http_ready = False

    assert catalog_readiness(app) == dict.fromkeys(("onboarding", "inbox-service", "lark-service"), False)
    assert _state(app, "onboarding.status") == ("disabled", False, None)
    assert _state(app, "message.query") == ("not-ready", False, "RESTORE_IN_PROGRESS")

    app._onboarding_http_ready = True
    assert _state(app, "onboarding.status") == ("not-ready", False, "RESTORE_IN_PROGRESS")

    app._restore_done.set()
    assert _state(app, "onboarding.status") == ("available", True, None)
    services = (("message.query", "_inbox", "inbox-service"), ("adapter.identities.list", "_lark_client", "lark-service"))
    for method, slot, fact in services:
        assert _state(app, method) == ("not-ready", False, "SERVICE_NOT_READY")
        setattr(app, slot, 0)
        assert catalog_readiness(app)[fact] is True
        assert _state(app, method) == ("available", True, None)
        setattr(app, slot, None)
        assert catalog_readiness(app)[fact] is False
        assert _state(app, method) == ("not-ready", False, "SERVICE_NOT_READY")

    assert catalog_readiness(app)["onboarding"] is True
    app._restore_done.clear()
    assert _state(app, "message.query") == ("not-ready", False, "RESTORE_IN_PROGRESS")


@pytest.mark.parametrize(("method", "params"), [
    ("daemon.proxy.get", {}),
    ("daemon.proxy.set", {"expectedRevision": 0, "mode": "off", "noProxy": []}),
    ("daemon.proxy.test", {"expectedRevision": 0}),
])
def test_unavailable_daemon_proxy_keeps_wire_error(method, params):
    app = SimpleNamespace(daemon_proxy=None)
    with pytest.raises(DaemonRequestError) as raised:
        METHOD_REGISTRY.invoke(app, method, params, trusted_message_origin="ipc")
    assert raised.value.code == ipc_errors.SERVICE_UNAVAILABLE
    assert str(raised.value) == "Daemon proxy service is unavailable."
    assert raised.value.data is None
