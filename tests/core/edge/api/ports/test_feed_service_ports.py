"""The serving daemon and shared doubles expose the required application operations."""

from mobe.core.app.application import DaemonApplication
from mobe.core.edge.api.interface import FeedPort, ServiceConnectPort
from tests.support.application_port.messaging.feed import FakeFeedPort
from tests.support.application_port.service_connect import FakeServiceConnectPort


def test_feed_port_conformance():
    app = DaemonApplication.__new__(DaemonApplication)
    for receiver in (app, FakeFeedPort()):
        assert isinstance(receiver, FeedPort)
        assert callable(receiver.publish_feed_block)
        assert callable(receiver.dispatch_feed_request)
    assert not hasattr(app, "_ipc_feed_blocks_publish")
    assert not hasattr(app, "_ipc_feed_request")


def test_service_connect_port_conformance():
    app = DaemonApplication.__new__(DaemonApplication)
    for receiver in (app, FakeServiceConnectPort()):
        assert isinstance(receiver, ServiceConnectPort)
        assert callable(receiver.dispatch_service_connect)
    assert not hasattr(app, "_handle_service_connect")
