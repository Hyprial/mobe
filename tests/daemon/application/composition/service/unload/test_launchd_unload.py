from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from mobe.core.app.operations.service import ServiceCommandError
from mobe.core.app.operations.service import supervisor as service_module
from tests.daemon.application.composition.service.test_service_supervision import (
    LaunchdSupervisor,
    manager,
)


def test_unload_keeps_waiting_when_one_status_query_fails(tmp_path: Path) -> None:
    runner = LaunchdSupervisor()
    prints = []

    def run(command, *, timeout=None):  # type: ignore[no-untyped-def]
        command = tuple(command)
        if command[:2] == ("launchctl", "print") and (
            "launchctl",
            "bootout",
        ) in {c[:2] for c in runner.commands}:
            prints.append(command)
            if len(prints) == 1:
                raise subprocess.TimeoutExpired(command, timeout)
        return runner(command, timeout=timeout)

    service = manager(tmp_path, run)
    service.sleep = lambda _seconds: None

    service._unload()

    assert len(prints) >= 2


def test_unload_window_covers_the_template_exit_timeout(tmp_path: Path) -> None:
    rendered = manager(tmp_path, LaunchdSupervisor())._rendered()
    declared = rendered.split("<key>ExitTimeOut</key>")[1].split("<integer>")[1].split("<")[0]
    assert float(declared) == service_module.SUPERVISOR_EXIT_TIMEOUT_SECONDS


def test_unload_waits_for_slow_launchd_bootout_after_command_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    runner = LaunchdSupervisor()
    original_runner = runner

    def run(command, *, timeout=None):  # type: ignore[no-untyped-def]
        command = tuple(command)
        if command[:2] == ("launchctl", "bootout"):
            original_runner.commands.append(command)
            raise subprocess.TimeoutExpired(command, timeout)
        if command[:2] == ("launchctl", "print") and clock[0] >= 100.0:
            original_runner.loaded = False
        return original_runner(command, timeout=timeout)

    service = manager(tmp_path, run)
    service.sleep = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    monkeypatch.setattr(service_module.time, "monotonic", lambda: clock[0])

    service._unload()

    assert clock[0] >= 100.0
    assert clock[0] < 150.0


@pytest.mark.parametrize(
    ("reason", "message", "waits"),
    [
        ("manager-command-unavailable", "^print broke$", False),
        ("manager-command-failed", "last status error: print broke", True),
    ],
)
def test_unload_waits_unless_launchctl_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str, message: str, waits: bool
) -> None:
    clock = [0.0]
    runner = LaunchdSupervisor()

    def run(command, *, timeout=None):  # type: ignore[no-untyped-def]
        command = tuple(command)
        if command[:2] == ("launchctl", "print"):
            raise ServiceCommandError("print broke", reason=reason)
        return runner(command, timeout=timeout)

    service = manager(tmp_path, run)
    service.sleep = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    monkeypatch.setattr(service_module.time, "monotonic", lambda: clock[0])

    with pytest.raises(ServiceCommandError, match=message):
        service._unload()

    assert (clock[0] > 120.0) is waits
