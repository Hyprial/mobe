"""The serving daemon and shared fakes expose model and notification operations."""

from mobe.core.app.application import DaemonApplication
from mobe.core.edge.api.interface import ModelConfigurationPort, NotificationsPort
from tests.support.application_port.messaging.notifications import FakeNotificationsPort
from tests.support.application_port.model import FakeModelConfigurationPort


def test_model_configuration_port_conformance():
    app = DaemonApplication.__new__(DaemonApplication)
    for receiver in (app, FakeModelConfigurationPort()):
        assert isinstance(receiver, ModelConfigurationPort)
        assert callable(receiver.dispatch_model_action)
    assert hasattr(app, "dispatch_model_action")
    assert not hasattr(app, "_ipc_agent_model_action")


def test_notifications_port_conformance():
    app = DaemonApplication.__new__(DaemonApplication)
    for receiver in (app, FakeNotificationsPort()):
        assert isinstance(receiver, NotificationsPort)
        assert callable(receiver.dispatch_notification)
    assert hasattr(app, "dispatch_notification")
    assert not hasattr(app, "_ipc_notifications")
