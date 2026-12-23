"""The serving daemon and shared doubles expose the required application operations."""

from functools import partial
from unittest.mock import Mock

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.domain.cells.service_grants import handle_service_grants
from mobe.core.edge.api.interface import FeedPort, ServiceConnectPort
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors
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
        assert callable(receiver.dispatch_service_grants)
    assert not hasattr(app, "_handle_service_connect")


@pytest.mark.parametrize("method", ("service.grant", "service.revoke", "service.grants"))
def test_grant_binding_calls_the_application_port(method):
    error = DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "grant service unavailable")

    class App(FakeServiceConnectPort):
        def __init__(self):
            self._require_orgfs_runtime = Mock(side_effect=error)
            self.grant_dispatch = Mock(wraps=partial(handle_service_grants, self))

        def dispatch_service_grants(self, method, params):
            return self.grant_dispatch(method, params)

    app = App()
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None
    params = {"org": "group-test"}
    with pytest.raises(DaemonRequestError) as raised:
        binding.handler(app, params)
    assert raised.value is error
    app.grant_dispatch.assert_called_once_with(method, params)
