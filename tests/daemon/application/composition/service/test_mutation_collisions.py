"""All mutation entry points must preserve a foreign loaded job."""

from pathlib import Path
from subprocess import CompletedProcess

import pytest

from mobe.core.app.operations.service import (
    LAUNCHD_LABEL,
    ServiceConfig,
    ServiceManager,
    ServiceOwnershipError,
)
from mobe.core.app.operations.service import manager as service_manager


def collision_manager(tmp_path, platform, local, commands):
    home = tmp_path / "home"
    home.mkdir()

    def runner(command, **_kwargs):
        command = tuple(command)
        commands.append(command)
        if command[:2] == ("launchctl", "print"):
            stdout = "path = /foreign/daemon.plist\nstate = running\npid = 5252\n"
        elif command[:3] == ("systemctl", "--user", "show"):
            stdout = (
                "LoadState=loaded\nActiveState=active\nSubState=running\n"
                "MainPID=5252\nFragmentPath=/foreign/mobe.service\n"
            )
        else:
            stdout = "no\n"
        return CompletedProcess(command, 0, stdout, "")

    manager = ServiceManager(
        ServiceConfig(Path("/opt/mobe"), home, home / ".mobe", home / "state"),
        platform=platform, runner=runner, uid=501, sleep=lambda _: None,
    )
    if local != "absent":
        manager.unit_path.parent.mkdir(parents=True)
        text = manager._rendered()
        if local == "drift":
            text += "\n"
        manager.unit_path.write_text(text)
    return manager


def snapshot(home):
    return {str(p.relative_to(home)): p.read_bytes() for p in home.rglob("*") if p.is_file()}


def mutations(commands):
    return [c for c in commands if not (
        c[:2] in (("launchctl", "print"), ("loginctl", "show-user"))
        or c[:3] == ("systemctl", "--user", "show")
    )]


@pytest.mark.parametrize("platform", ["launchd", "systemd"])
@pytest.mark.parametrize("local", ["absent", "matching", "drift"])
@pytest.mark.parametrize("operation", ["install", "uninstall", "restart", "reconcile"])
def test_all_mutations_refuse_collision_before_any_side_effect(
    tmp_path, monkeypatch, platform, local, operation,
):
    commands = []
    manager = collision_manager(tmp_path, platform, local, commands)
    before = snapshot(manager.config.home)
    effects = []
    # These private helpers must only be reachable after the shared guard.
    for name in ("_load", "_unload", "_backup_existing", "_atomic_write"):
        monkeypatch.setattr(manager, name, lambda *a, _name=name: effects.append(_name))
    manager.handoff_standalone = lambda: effects.append("handoff")
    try:
        with pytest.raises(ServiceOwnershipError) as refused:
            if operation == "restart":
                manager.restart(lambda: 5252, attempts=1)
            elif operation == "reconcile":
                manager.reconcile(lambda: 5252, stop_stray=effects.append)
            else:
                getattr(manager, operation)()
        assert refused.value.reason == (
            "supervisor-file-missing" if local == "absent" else "supervisor-label-foreign"
        )
    finally:
        assert mutations(commands) == []
        assert effects == []
        assert snapshot(manager.config.home) == before


@pytest.mark.parametrize("platform", ["launchd", "systemd"])
def test_cli_restart_wrapper_keeps_collision_guard(tmp_path, monkeypatch, platform):
    from types import SimpleNamespace

    from mobe.cli.commands.common.support import CliError
    from mobe.cli.commands.daemon import service as cli

    monkeypatch.setattr(cli, "get_services", lambda: SimpleNamespace(CliError=CliError))
    commands = []
    manager = collision_manager(tmp_path, platform, "matching", commands)
    monkeypatch.setattr(cli, "_service_manager", lambda: manager)
    with pytest.raises(CliError):
        cli.restart_supervised_daemon(5252)
    assert mutations(commands) == []


@pytest.mark.parametrize("platform", ["launchd", "systemd"])
@pytest.mark.parametrize("local", ["absent", "matching", "drift"])
def test_doctor_fix_refuses_before_stopping_or_writing(tmp_path, monkeypatch, platform, local):
    from mobe.cli.commands.daemon import service as cli

    commands = []
    manager = collision_manager(tmp_path, platform, local, commands)
    before = snapshot(manager.config.home)
    stopped = []
    monkeypatch.setattr(cli, "_service_manager", lambda: manager)
    monkeypatch.setattr(cli, "_serving_daemon_pid", lambda: 5252)
    monkeypatch.setattr(cli, "_stop_stray_daemon", stopped.append)
    result = cli.daemon_service_doctor_check(serving_pid=5252, fix=True)
    assert result["status"] == "fail"
    assert result["metrics"]["reason"] in (
        "supervisor-file-missing", "supervisor-label-foreign",
    )
    assert stopped == []
    assert mutations(commands) == []
    assert snapshot(manager.config.home) == before


class LoadedLaunchd:
    def __init__(self) -> None:
        self.commands = []

    def __call__(self, command, **_kwargs):
        command = tuple(command)
        self.commands.append(command)
        if command[:2] == ("launchctl", "print"):
            return CompletedProcess(command, 0, "state = running\npid = 4242\n", "")
        return CompletedProcess(command, 0, "", "")


def test_install_refuses_from_loaded_daemon_process_tree(tmp_path, monkeypatch) -> None:
    runner = LoadedLaunchd()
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
        parent_pid=lambda pid: 4242 if pid == 6000 else None,
    )
    manager.unit_path.parent.mkdir(parents=True, mode=0o700)
    old = manager._rendered().replace(
        "<key>ProcessType</key>\n  <string>Interactive</string>",
        "<key>ProcessType</key>\n  <string>Background</string>",
    )
    manager.unit_path.write_text(old, encoding="utf-8")
    manager.unit_path.chmod(0o644)
    monkeypatch.setattr(service_manager.os, "getpid", lambda: 6000)

    with pytest.raises(ServiceOwnershipError, match="bootout would terminate the caller"):
        manager.install(preserve_priority=False)

    assert not any(command[:2] == ("launchctl", "bootout") for command in runner.commands)


def background_manager(tmp_path, parent_pid):
    runner = LoadedLaunchd()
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
        parent_pid=parent_pid,
    )
    manager.unit_path.parent.mkdir(parents=True, mode=0o700)
    manager.unit_path.write_text(
        manager._rendered().replace(
            "<key>ProcessType</key>\n  <string>Interactive</string>",
            "<key>ProcessType</key>\n  <string>Background</string>",
        ),
        encoding="utf-8",
    )
    manager.unit_path.chmod(0o644)
    return manager, runner


def test_reconcile_refuses_daemon_tree_before_stopping_stray(tmp_path, monkeypatch) -> None:
    manager, runner = background_manager(
        tmp_path, lambda pid: 4242 if pid == 6000 else None
    )
    monkeypatch.setattr(service_manager.os, "getpid", lambda: 6000)
    stops = []

    with pytest.raises(ServiceOwnershipError, match="bootout would terminate the caller"):
        manager.reconcile(lambda: 9001, stop_stray=stops.append)

    assert stops == []
    assert not any(command[:2] == ("launchctl", "bootout") for command in runner.commands)
    assert not list(manager.unit_path.parent.glob(manager.unit_path.name + ".backup.*"))


def test_reconcile_uses_service_environment_when_parent_lookup_is_missing(
    tmp_path, monkeypatch
) -> None:
    manager, _runner = background_manager(tmp_path, lambda _pid: None)
    monkeypatch.setattr(service_manager.os, "getpid", lambda: 6000)
    monkeypatch.setenv("MOBE_SERVICE_MANAGED", "1")
    monkeypatch.setenv("MOBE_SERVICE_MANAGER", "launchd")
    monkeypatch.setenv("MOBE_SERVICE_UNIT", LAUNCHD_LABEL)
    monkeypatch.setenv("MOBE_HOME", str(manager.config.mobe_home.resolve()))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(manager.config.state_dir.resolve()))

    with pytest.raises(ServiceOwnershipError, match="bootout would terminate the caller"):
        manager.reconcile(lambda: 9001, stop_stray=lambda _pid: None)


def test_reconcile_refuses_when_parent_lookup_cannot_determine_caller(
    tmp_path, monkeypatch
) -> None:
    manager, _runner = background_manager(tmp_path, lambda _pid: None)
    monkeypatch.setattr(service_manager.os, "getpid", lambda: 6000)

    with pytest.raises(
        ServiceOwnershipError,
        match="could not check whether this command runs inside the daemon",
    ):
        manager.reconcile(lambda: 9001, stop_stray=lambda _pid: None)
