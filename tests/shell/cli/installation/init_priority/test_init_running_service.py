"""#2283: `mobe init` under another proxy environment leaves a running daemon alone."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common.root import app as cli_root_app
from mobe.cli.commands.common.services import get_services
from mobe.core.app.operations.service import ServiceConfig, ServiceManager
from tests.daemon.application.composition.service.running_unit.test_running_unit import (
    FINDER,
    TERMINAL,
    Supervisor,
)
from tests.shell.cli.installation.test_cli_init import _isolate
import mobe.cli.commands.daemon.service as service_module
import mobe.cli.runtime.entry  # noqa: F401


def _use(monkeypatch: pytest.MonkeyPatch, environment: dict[str, str]) -> None:
    for name in TERMINAL:
        monkeypatch.delenv(name, raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def supervisor(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Supervisor:
    _isolate(monkeypatch, tmp_path)
    fake = Supervisor("launchd")

    def manager() -> ServiceManager:
        return ServiceManager(
            ServiceConfig(
                executable=Path("/opt/mobe/bin/mobe"),
                home=tmp_path,
                mobe_home=tmp_path / ".mobe",
                state_dir=tmp_path / "state",
            ),
            platform="launchd",
            service_home=tmp_path,
            runner=fake,
            uid=501,
            sleep=lambda _seconds: None,
        )

    services = get_services()
    monkeypatch.setattr(services, "_complete_initialization", lambda **_kwargs: {"ok": True})
    monkeypatch.setattr(service_module, "_service_platform", lambda: "launchd")
    monkeypatch.setattr(service_module, "_service_manager", manager)
    monkeypatch.setattr(
        service_module, "_serving_daemon_pid", lambda *_args: fake.pid if fake.loaded else None
    )
    return fake


def _run(*arguments: str) -> dict[str, Any]:
    result = CliRunner().invoke(cli_root_app, [*arguments, "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    ("writer", "opener"),
    [(TERMINAL, FINDER), (FINDER, TERMINAL)],
    ids=["terminal-then-finder", "finder-then-terminal"],
)
def test_init_keeps_the_daemon_pid_then_doctor_reports_and_install_rewrites(
    monkeypatch: pytest.MonkeyPatch,
    supervisor: Supervisor,
    writer: dict[str, str],
    opener: dict[str, str],
) -> None:
    _use(monkeypatch, writer)
    first = _run("init", "--service")["service"]
    unit = Path(first["unitPath"])
    before = unit.read_bytes()

    _use(monkeypatch, opener)
    second = _run("init", "--service")["service"]

    assert first["ok"] is second["ok"] is True
    assert second["servingPid"] == first["servingPid"]
    assert unit.read_bytes() == before
    assert supervisor.starts == 1

    check = service_module.daemon_service_doctor_check(serving_pid=supervisor.pid, fix=False)
    assert check is not None and check["status"] == "fail"
    assert "differs from the rendered template" in check["detail"]

    installed = _run("daemon", "service", "install", "--yes")
    assert installed["templateMatches"] is True
    assert supervisor.starts == 2
