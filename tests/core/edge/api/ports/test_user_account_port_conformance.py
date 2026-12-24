"""The serving daemon and shared fake expose the user key and owner profile operations."""

from mobe.core.app.application import DaemonApplication
from mobe.core.edge.api.interface import UserAccountPort
from tests.support.application_port.user_account import FakeUserAccountPort


def test_user_account_port_conformance():
    app = DaemonApplication.__new__(DaemonApplication)
    for receiver in (app, FakeUserAccountPort()):
        assert isinstance(receiver, UserAccountPort)
        assert callable(receiver.preauthorize_user_key)
        assert callable(receiver.dispatch_user_key)
        assert callable(receiver.owner_user_profile)
    assert hasattr(app, "preauthorize_user_key")
    assert not hasattr(app, "_ipc_user_key_preauthorize")
    assert hasattr(app, "dispatch_user_key")
    assert not hasattr(app, "_ipc_user_key_handle")
    assert hasattr(app, "owner_user_profile")
    assert not hasattr(app, "_ipc_user_profile")
