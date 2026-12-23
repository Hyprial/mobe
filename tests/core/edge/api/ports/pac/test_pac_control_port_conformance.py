"""The serving daemon and shared fake expose the PAC control operations."""

from mobe.core.app.application import DaemonApplication
from mobe.core.edge.api.interface import PacControlPort
from tests.support.application_port.pac.control import FakePacControlPort


def test_pac_control_port_conformance():
    app = DaemonApplication.__new__(DaemonApplication)
    for receiver in (app, FakePacControlPort()):
        assert isinstance(receiver, PacControlPort)
        assert callable(receiver.dispatch_pac_write)
        assert callable(receiver.preview_pac_gc)
    assert not hasattr(app, "_ipc_pac_write")
    assert not hasattr(app, "_ipc_pac_gc_preview")
