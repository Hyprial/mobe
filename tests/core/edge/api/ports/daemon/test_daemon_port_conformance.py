"""Serving and bootstrap implement the ports used by their daemon requests."""

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.onboarding.bootstrap.wire import _WireApplication
from mobe.core.edge.api.interface import DaemonPort, DaemonProxyPort, DaemonProxyService
from tests.daemon.ipc.contracts.maintenance.restore_light.support import isolated_app_context
from tests.support.application_port.daemon import FakeDaemonProxyPort, FakeDaemonPort


def test_serving_daemon_conforms_to_status_and_lifecycle_ports():
    app = DaemonApplication.__new__(DaemonApplication)
    app.epoch = "epoch-conformance"
    assert isinstance(app, DaemonPort)
    assert isinstance(FakeDaemonPort(), DaemonPort)
    assert callable(app.is_restore_complete)
    assert callable(app.read_daemon_ping)
    assert callable(app.request_daemon_shutdown)
    assert not hasattr(app, "_ipc_ping")
    assert not hasattr(app, "_ipc_shutdown")


def test_serving_and_bootstrap_expose_the_same_proxy_operations(tmp_path):
    bootstrap = _WireApplication(tmp_path / "state", mobe_home=tmp_path)
    assert not isinstance(bootstrap, DaemonPort)
    with isolated_app_context() as serving:
        for app in (serving, bootstrap):
            assert isinstance(app, DaemonProxyPort)
            proxy = app.daemon_proxy
            assert isinstance(proxy, DaemonProxyService)
            assert callable(proxy.get)
            assert callable(proxy.set)
            assert callable(proxy.test)
    assert isinstance(FakeDaemonProxyPort(), DaemonProxyPort)
