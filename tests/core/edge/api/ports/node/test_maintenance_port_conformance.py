"""Runtime conformance tests for the edge.api maintenance port (#1452, #1357 slice 8)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.messaging.status.views import _StatusViewsMixin
from mobe.core.app.application.wiring.services import _WiringServicesMixin
from mobe.core.app.configuration.operator_settings import _OperatorSettingsMixin
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.edge.api.interface import MaintenancePort
from mobe.core.edge.api.ipc.router import _IpcDispatchMixin
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.edge.api.request_catalog.maintenance.read_specs import (
    _STATUS_EXAMPLE,
    autoupdate_status,
)
from mobe.core.edge.api.request_catalog.maintenance.update_settings import (
    SCRIPT_SETTINGS,
    configure as autoupdate_configure,
)
from mobe.core.edge.api.request_catalog.upgrade.methods import (
    run as upgrade_steps_run,
    status as upgrade_steps_status,
)
from mobe.kernel import DaemonRequestError, ipc_errors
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
        assert isinstance(app.autoupdate_ready, bool)
        assert app.autoupdate_ready is (app._autoupdate is not None)
        with pytest.raises(AttributeError):
            app.autoupdate_ready = False  # type: ignore[misc]
        assert DaemonApplication.config_get is _OperatorSettingsMixin.config_get
        assert DaemonApplication.autoupdate_status is _IpcDispatchMixin.autoupdate_status
        assert DaemonApplication.autoupdate_check is _IpcDispatchMixin.autoupdate_check
        assert DaemonApplication.autoupdate_trigger is _IpcDispatchMixin.autoupdate_trigger
        assert DaemonApplication.autoupdate_configure is _IpcDispatchMixin.autoupdate_configure
        assert DaemonApplication.ps is _StatusViewsMixin.ps
        assert DaemonApplication.upgrade_steps_status is _WiringServicesMixin.upgrade_steps_status
        assert DaemonApplication.upgrade_steps_run is _WiringServicesMixin.upgrade_steps_run
    finally:
        app._close()
        app._close_home_lease()


def test_fake_base_satisfies_the_port_and_names_the_missing_method() -> None:
    fake = FakeMaintenancePort()
    assert isinstance(fake, MaintenancePort)

    calls = (
        ("autoupdate_ready", lambda: fake.autoupdate_ready),
        ("config_get", lambda: fake.config_get()),
        ("autoupdate_status", lambda: fake.autoupdate_status()),
        ("autoupdate_check", lambda: fake.autoupdate_check()),
        ("autoupdate_trigger", lambda: fake.autoupdate_trigger()),
        ("autoupdate_configure", lambda: fake.autoupdate_configure({})),
        ("ps", lambda: fake.ps({})),
        ("upgrade_steps_status", lambda: fake.upgrade_steps_status()),
        ("upgrade_steps_run", lambda: fake.upgrade_steps_run(membership_migration=lambda: None)),
    )
    for name, call in calls:
        with pytest.raises(NotImplementedError, match=f"^{name}$"):
            call()


def test_the_handlers_only_call_the_port() -> None:
    seen: list[tuple[str, Any]] = []

    class Port(FakeMaintenancePort):
        @property
        def autoupdate_ready(self) -> bool:
            return True

        def config_get(self) -> dict[str, Any]:
            return {"settings": {}, "invalid": []}

        def autoupdate_status(self) -> Any:
            return dict(_STATUS_EXAMPLE)

        def autoupdate_check(self) -> Any:
            return {"currentVersion": "1", "availableVersion": "2", "track": "nightly", "availableDecision": "upgrade"}

        def autoupdate_trigger(self) -> Any:
            return {"ok": True, "triggered": True}

        def autoupdate_configure(self, params: Mapping[str, Any]) -> Any:
            seen.append(("configure", dict(params)))
            return dict(SCRIPT_SETTINGS)

        def ps(self, params: Mapping[str, Any]) -> Any:
            seen.append(("ps", dict(params)))
            return {"daemon": {"running": True}}

        def upgrade_steps_status(self) -> dict[str, Any]:
            return {"steps": [], "pending": [], "legacyArgvFiles": [], "legacyProcesses": []}

        def upgrade_steps_run(self, *, membership_migration: Any) -> dict[str, Any]:
            seen.append(("run", callable(membership_migration)))
            return {"steps": [], "pending": []}

    port = Port()
    assert METHOD_REGISTRY.get("config.get").handler(port, {}) == {"settings": {}, "invalid": []}
    assert autoupdate_status(port, {}) == _STATUS_EXAMPLE
    assert METHOD_REGISTRY.get("autoupdate.check").handler(port, {}) == port.autoupdate_check()
    assert autoupdate_configure(port, {"enabled": False}) == SCRIPT_SETTINGS
    assert METHOD_REGISTRY.get("autoupdate.trigger").handler(port, {}) == {"ok": True, "triggered": True}
    assert METHOD_REGISTRY.get("ps").handler(port, {"refresh": True}) == {"daemon": {"running": True}}
    assert METHOD_REGISTRY.get("upgrade.steps.status").handler(port, {}) == {
        "steps": [],
        "pending": [],
        "legacyArgvFiles": [],
        "legacyProcesses": [],
    }
    assert upgrade_steps_status(port, {}) == {
        "steps": [],
        "pending": [],
        "legacyArgvFiles": [],
        "legacyProcesses": [],
    }
    assert upgrade_steps_run(port, {"apply": True}) == {"steps": [], "pending": []}
    assert seen == [("configure", {"enabled": False}), ("ps", {"refresh": True}), ("run", True)]


def test_not_ready_guards_and_unguarded_trigger() -> None:
    class NotReadyPort(FakeMaintenancePort):
        @property
        def autoupdate_ready(self) -> bool:
            return False

        def autoupdate_trigger(self) -> Any:
            raise AttributeError("'NoneType' object has no attribute 'trigger'")

    port = NotReadyPort()
    with pytest.raises(DaemonRequestError) as status_error:
        autoupdate_status(port, {})
    assert status_error.value.code == ipc_errors.DAEMON_NOT_READY

    with pytest.raises(DaemonRequestError) as check_error:
        METHOD_REGISTRY.get("autoupdate.check").handler(port, {})
    assert check_error.value.code == ipc_errors.DAEMON_NOT_READY

    with pytest.raises(DaemonRequestError) as configure_error:
        autoupdate_configure(port, {"enabled": False})
    assert configure_error.value.code == ipc_errors.DAEMON_NOT_READY

    with pytest.raises(AttributeError):
        METHOD_REGISTRY.get("autoupdate.trigger").handler(port, {})
