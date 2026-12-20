"""Runtime conformance tests for the edge.api maintenance port (#1452)."""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.edge.api.interface import MaintenancePort
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from tests.support.application_port import FakeMaintenancePort


def test_daemon_application_satisfies_the_maintenance_port(tmp_path: Path) -> None:
    app = DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id="node-port-check",
        mobe_home=tmp_path,
        owner="owner",
        **daemon_dependencies(),
    )
    try:
        assert isinstance(app, MaintenancePort)
    finally:
        app._close()
        app._close_home_lease()


def test_fake_base_satisfies_the_port_and_names_the_missing_method() -> None:
    fake = FakeMaintenancePort()
    assert isinstance(fake, MaintenancePort)
    with pytest.raises(NotImplementedError, match="config_get"):
        fake.config_get()


def test_the_handler_only_calls_the_port() -> None:
    class Port(FakeMaintenancePort):
        def config_get(self):
            return {"settings": {}, "invalid": []}

    binding = METHOD_REGISTRY.get("config.get")
    assert binding is not None
    assert binding.handler(Port(), {}) == {"settings": {}, "invalid": []}
