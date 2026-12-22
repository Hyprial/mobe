from __future__ import annotations

import json
from pathlib import Path
import subprocess
from typing import Any

from typer.testing import CliRunner

from mobe.cli.commands.common.root import app as cli_root_app
from mobe.cli.commands.common.services import get_services
from mobe.core.app.operations.service import ServiceConfig, ServiceManager
from tests.shell.cli.installation.test_cli_init import _isolate
import mobe.cli.commands.daemon.service as service_module
import mobe.cli.runtime.entry  # noqa: F401


def test_init_preserves_loaded_background_service_priority(
    monkeypatch: Any, tmp_path: Path
) -> None:
    _isolate(monkeypatch, tmp_path)
    calls: list[tuple[str, ...]] = []

    def runner(command, **_kwargs):  # type: ignore[no-untyped-def]
        command = tuple(command)
        calls.append(command)
        if command[:2] == ("launchctl", "print"):
            return subprocess.CompletedProcess(
                command, 0, "state = running\n\tpid = 4242\n", ""
            )
        if command[:2] in (("launchctl", "bootout"), ("launchctl", "bootstrap")):
            raise AssertionError("init must not reload a priority-only drift")
        return subprocess.CompletedProcess(command, 0, "", "")

    manager = ServiceManager(
        ServiceConfig(
            executable=Path("/opt/mobe/bin/mobe"),
            home=tmp_path,
            mobe_home=tmp_path / ".mobe",
            state_dir=tmp_path / "state",
        ),
        platform="launchd",
        service_home=tmp_path,
        runner=runner,
        uid=501,
        sleep=lambda _seconds: None,
    )
    manager.unit_path.parent.mkdir(parents=True, mode=0o700)
    old = manager._rendered().replace(
        "<key>ProcessType</key>\n  <string>Interactive</string>",
        "<key>ProcessType</key>\n  <string>Background</string>",
    )
    manager.unit_path.write_text(old, encoding="utf-8")
    manager.unit_path.chmod(0o644)
    before = manager.unit_path.read_bytes()

    services = get_services()
    monkeypatch.setattr(services, "_complete_initialization", lambda **_kwargs: {"ok": True})
    monkeypatch.setattr(service_module, "_service_platform", lambda: "launchd")
    monkeypatch.setattr(service_module, "_service_manager", lambda: manager)
    monkeypatch.setattr(service_module, "_run_service", service_module._run_service)
    monkeypatch.setattr(service_module, "_serving_daemon_pid", lambda *_args: 4242)
    result = CliRunner().invoke(cli_root_app, ["init", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["service"]["ok"] is True
    assert manager.unit_path.read_bytes() == before
    assert not any(
        command[:2] in (("launchctl", "bootout"), ("launchctl", "bootstrap"))
        for command in calls
    )
