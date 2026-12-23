"""Serving application conformance and required members at the direct handler boundary."""

from types import SimpleNamespace

import pytest

from mobe.core.edge.api.interface import AgentDirectory, SecretCatalogPort, TeleportPort, WorkerRelayPort
from mobe.core.edge.api.request_catalog.setup import secret_catalog
from mobe.core.edge.api.request_catalog.worker_relay import _handle_worker_channel_request
from tests.daemon.ipc.contracts.agent.test_read_specs import app as app
from tests.support.application_port.messaging.worker_relay import FakeWorkerRelayPort
from tests.support.application_port.model import FakeSecretCatalogPort
from tests.support.application_port.node.agent import FakeTeleportPort


@pytest.mark.parametrize(
    ("port", "fake", "member"),
    [
        (SecretCatalogPort, FakeSecretCatalogPort(), "list_saved_secret_catalog"),
        (WorkerRelayPort, FakeWorkerRelayPort(), "dispatch_worker_relay"),
    ],
)
def test_read_and_relay_port_conformance(app, port, fake, member):
    for receiver in (app, fake):
        assert isinstance(receiver, port)
        assert callable(getattr(receiver, member))
    if port is WorkerRelayPort:
        assert not hasattr(app, "_ipc_worker_channel_request")


def test_teleport_port_conformance(app):
    assert isinstance(app, TeleportPort)
    assert isinstance(app.agents, AgentDirectory)
    assert isinstance(FakeTeleportPort(app.agents), TeleportPort)


@pytest.mark.parametrize(
    ("handler", "member"),
    [
        (secret_catalog, "list_saved_secret_catalog"),
        (_handle_worker_channel_request, "dispatch_worker_relay"),
    ],
)
def test_direct_handler_requires_its_port_member(tmp_path, handler, member):
    receiver = SimpleNamespace(mobe_home=tmp_path)
    with pytest.raises(AttributeError) as caught:
        handler(receiver, {}, trusted_message_origin="ipc")
    assert caught.value.obj is receiver
    assert caught.value.name == member


def test_worker_relay_cannot_call_a_none_port_member():
    receiver = SimpleNamespace(dispatch_worker_relay=None)
    with pytest.raises(TypeError, match="'NoneType' object is not callable"):
        _handle_worker_channel_request(receiver, {})
