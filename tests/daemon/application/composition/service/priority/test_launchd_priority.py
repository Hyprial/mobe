from __future__ import annotations

import os
from pathlib import Path

import pytest

from mobe.core.app.operations.service import (
    ServiceCommandError,
    ServiceConfig,
    ServiceManager,
    ServiceOwnershipError,
)
from tests.daemon.application.composition.service.test_daemon_service import FakeLaunchd


def _manager(tmp_path: Path, runner: FakeLaunchd) -> ServiceManager:
    return ServiceManager(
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


def _background(text: str) -> str:
    return text.replace(
        "<key>ProcessType</key>\n  <string>Interactive</string>",
        "<key>ProcessType</key>\n  <string>Background</string>",
    )


def test_install_repairs_a_broken_plist_without_parser_failure(tmp_path: Path) -> None:
    runner = FakeLaunchd()
    runner.loaded = True
    manager = _manager(tmp_path, runner)
    manager.unit_path.parent.mkdir(parents=True, mode=0o700)
    manager.unit_path.write_text(manager._rendered()[:-10], encoding="utf-8")
    manager.unit_path.chmod(0o644)

    with pytest.raises(ServiceOwnershipError, match="foreign service file"):
        manager.install(preserve_priority=False)


def test_default_install_preserves_an_existing_background_priority_unit(
    tmp_path: Path,
) -> None:
    runner = FakeLaunchd()
    runner.loaded = True
    manager = _manager(tmp_path, runner)
    manager.unit_path.parent.mkdir(parents=True, mode=0o700)
    old = _background(manager._rendered())
    manager.unit_path.write_text(old, encoding="utf-8")
    os.chmod(manager.unit_path, 0o644)

    installed = manager.install()

    assert installed.changed is False
    assert manager.unit_path.read_text(encoding="utf-8") == old
    assert not any(command[:2] == ("launchctl", "bootout") for command in runner.commands)


def test_install_does_not_claim_daemon_stopped_after_bootstrap_failure(
    tmp_path: Path,
) -> None:
    runner = FakeLaunchd()
    runner.loaded = True
    manager = _manager(tmp_path, runner)

    def fail_bootstrap(command, *, timeout=None):  # type: ignore[no-untyped-def]
        if tuple(command)[:2] == ("launchctl", "bootstrap"):
            raise ServiceCommandError("bootstrap failed", reason="manager-command-failed")
        return runner(command, timeout=timeout)

    manager.runner = fail_bootstrap
    manager.unit_path.parent.mkdir(parents=True, mode=0o700)
    manager.unit_path.write_text(_background(manager._rendered()), encoding="utf-8")
    manager.unit_path.chmod(0o644)

    with pytest.raises(ServiceCommandError) as caught:
        manager.install(preserve_priority=False)

    assert "the daemon is stopped" not in str(caught.value)
    assert "mobe daemon service install --yes" not in str(caught.value)


def test_default_install_repairs_other_drift_and_keeps_background_priority(
    tmp_path: Path,
) -> None:
    runner = FakeLaunchd()
    runner.loaded = False
    manager = _manager(tmp_path, runner)
    manager.unit_path.parent.mkdir(parents=True, mode=0o700)
    existing = _background(manager._rendered()).replace(
        "<integer>5</integer>", "<integer>9</integer>", 1
    )
    manager.unit_path.write_text(existing, encoding="utf-8")
    manager.unit_path.chmod(0o644)

    installed = manager.install()

    assert installed.changed is True
    assert manager.unit_path.read_text(encoding="utf-8") == _background(manager._rendered())


def test_reconcile_repairs_background_priority_with_real_manager(
    tmp_path: Path,
) -> None:
    runner = FakeLaunchd()
    runner.loaded = False
    runner.bootstrap_attempts = 1
    manager = _manager(tmp_path, runner)
    manager.unit_path.parent.mkdir(parents=True, mode=0o700)
    manager.unit_path.write_text(
        _background(manager._rendered()).replace(
            "<integer>5</integer>", "<integer>9</integer>", 1
        ),
        encoding="utf-8",
    )
    manager.unit_path.chmod(0o644)

    manager.reconcile(lambda: None, stop_stray=lambda _pid: None)

    assert "<string>Interactive</string>" in manager.unit_path.read_text(
        encoding="utf-8"
    )
    assert any(command[:2] == ("launchctl", "bootstrap") for command in runner.commands)
