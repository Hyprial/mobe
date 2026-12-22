"""All mutation entry points must preserve a foreign loaded job."""

import signal
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired

import pytest

from mobe.core.app.operations.service import launchd_priority
from mobe.core.app.operations.service import manager as service_manager
from mobe.core.runtime.harness.runtime.interactive_env import project_interactive_environment
from mobe.core.app.operations.service import (
    ServiceCommandError,
    ServiceConfig,
    ServiceManager,
    ServiceOwnershipError,
)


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


class PriorityLaunchd:
    def __init__(
        self,
        *,
        bootstrap_failures: int = 0,
        unload_polls: int = 0,
        signal_during_bootout: bool = False,
        bootstrap_timeout: bool = False,
        second_bootout_failure: bool = False,
        signals_during_bootout: tuple[int, ...] = (),
    ) -> None:
        self.loaded = True
        self.job_pid = 5252
        self.bootstrap_failures = bootstrap_failures
        self.unload_polls = unload_polls
        self.signal_during_bootout = signal_during_bootout
        self.bootstrap_timeout = bootstrap_timeout
        self.second_bootout_failure = second_bootout_failure
        self.signals_during_bootout = signals_during_bootout
        self.bootout_calls = 0
        self._sent_signal = False
        self.commands: list[tuple[str, ...]] = []

    def __call__(self, command, **_kwargs):  # type: ignore[no-untyped-def]
        command = tuple(command)
        self.commands.append(command)
        if command[:2] == ("launchctl", "print"):
            if self.loaded and self.unload_polls:
                self.unload_polls -= 1
                if self.unload_polls == 0:
                    self.loaded = False
            if not self.loaded:
                return CompletedProcess(
                    command,
                    113,
                    "",
                    'Could not find service "com.hyprial.mobe.daemon" in domain for user gui: 501',
                )
            return CompletedProcess(
                command,
                0,
                f"state = running\n\tpid = {self.job_pid}\n",
                "",
            )
        if command[:2] == ("launchctl", "bootout"):
            self.bootout_calls += 1
            if self.second_bootout_failure and self.bootout_calls == 2:
                return CompletedProcess(command, 36, "", "Operation now in progress")
            if self.unload_polls == 0:
                self.loaded = False
            if self.signals_during_bootout and not self._sent_signal:
                self._sent_signal = True
                for signum in self.signals_during_bootout:
                    handler = signal.getsignal(signum)
                    if callable(handler):
                        handler(signum, None)
            elif self.signal_during_bootout and not self._sent_signal:
                self._sent_signal = True
                handler = signal.getsignal(signal.SIGTERM)
                if callable(handler):
                    handler(signal.SIGTERM, None)
        elif command[:2] == ("launchctl", "bootstrap"):
            if self.bootstrap_timeout:
                self.bootstrap_timeout = False
                raise TimeoutExpired(command, timeout=0.1)
            if self.bootstrap_failures:
                self.bootstrap_failures -= 1
                return CompletedProcess(command, 1, "", "bootstrap failed")
            self.loaded = True
            self.job_pid += 1
        elif command[:2] == ("launchctl", "kickstart"):
            self.job_pid += 1
        return CompletedProcess(command, 0, "", "")


def priority_manager(
    tmp_path: Path,
    runner: PriorityLaunchd,
    *,
    sleep=lambda _seconds: None,
) -> tuple[ServiceManager, str]:
    home = tmp_path / "home"
    home.mkdir()
    manager = ServiceManager(
        ServiceConfig(Path("/opt/mobe"), home, home / ".mobe", home / "state"),
        platform="launchd",
        service_home=home,
        runner=runner,
        uid=501,
        sleep=sleep,
    )
    manager.unit_path.parent.mkdir(parents=True, mode=0o700)
    old = manager._rendered().replace(
        "<key>ProcessType</key>\n  <string>Interactive</string>",
        "<key>ProcessType</key>\n  <string>Background</string>",
    )
    old = old.replace(
        "  </dict>\n  <key>RunAtLoad</key>",
        "    <key>HTTP_PROXY</key>\n    <string>http://user-edit</string>\n  </dict>\n  <key>RunAtLoad</key>",
        1,
    )
    manager.unit_path.write_text(old)
    manager.unit_path.chmod(0o644)
    return manager, old


def test_upgrade_migrates_only_process_type_and_preserves_user_bytes(tmp_path: Path) -> None:
    runner = PriorityLaunchd()
    manager, old = priority_manager(tmp_path, runner)

    status = manager.restart(
        lambda _timeout=1.0: runner.job_pid,
        timeout_seconds=60.0,
        upgrade_restart=True,
    )

    expected = old.replace(
        "<key>ProcessType</key>\n  <string>Background</string>",
        "<key>ProcessType</key>\n  <string>Interactive</string>",
    )
    assert status.supervision == "supervised"
    assert manager.unit_path.read_text() == expected
    assert "http://user-edit" in manager.unit_path.read_text()
    assert not any(command[:2] == ("launchctl", "kickstart") for command in runner.commands)
    assert sum(command[:2] == ("launchctl", "bootout") for command in runner.commands) == 1
    assert sum(command[:2] == ("launchctl", "bootstrap") for command in runner.commands) == 1


def test_second_upgrade_uses_plain_kickstart(tmp_path: Path) -> None:
    runner = PriorityLaunchd()
    manager, _old = priority_manager(tmp_path, runner)
    manager.restart(
        lambda _timeout=1.0: runner.job_pid,
        timeout_seconds=60.0,
        upgrade_restart=True,
    )
    runner.commands.clear()
    installed = manager.unit_path.read_text()

    manager.restart(
        lambda _timeout=1.0: runner.job_pid,
        timeout_seconds=60.0,
        upgrade_restart=True,
    )

    assert manager.unit_path.read_text() == installed
    assert any(command[:2] == ("launchctl", "kickstart") for command in runner.commands)
    assert not any(command[:2] == ("launchctl", "bootout") for command in runner.commands)


@pytest.mark.parametrize("bootstrap_failures", [1, 2])
def test_priority_migration_restores_old_service_after_bootstrap_failure(
    tmp_path: Path, bootstrap_failures: int
) -> None:
    runner = PriorityLaunchd(bootstrap_failures=bootstrap_failures)
    manager, old = priority_manager(tmp_path, runner)

    with pytest.raises(ServiceCommandError) as raised:
        manager.restart(
            lambda _timeout=1.0: runner.job_pid,
            timeout_seconds=60.0,
            upgrade_restart=True,
        )

    assert manager.unit_path.read_text() == old
    if bootstrap_failures == 1:
        assert "old service was restored and is running" in str(raised.value)
        assert manager.status().running is True
    else:
        assert "mobe daemon service install --yes" in str(raised.value)


def test_upgrade_avoids_migration_when_caller_is_in_service_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = PriorityLaunchd()
    manager, old = priority_manager(tmp_path, runner)
    manager.parent_pid = lambda pid: 5252 if pid == 6000 else None
    monkeypatch.setattr(service_manager.os, "getpid", lambda: 6000)

    manager.restart(
        lambda _timeout=1.0: runner.job_pid,
        timeout_seconds=60.0,
        upgrade_restart=True,
    )

    assert manager.unit_path.read_text() == old
    assert any(command[:2] == ("launchctl", "kickstart") for command in runner.commands)
    assert not any(command[:2] == ("launchctl", "bootout") for command in runner.commands)


def test_upgrade_leaves_standard_process_type_alone(tmp_path: Path) -> None:
    runner = PriorityLaunchd()
    manager, old = priority_manager(tmp_path, runner)
    old = old.replace(
        "<key>ProcessType</key>\n  <string>Background</string>",
        "<key>ProcessType</key>\n  <string>Standard</string>",
    )
    manager.unit_path.write_text(old)
    runner.commands.clear()

    manager.restart(
        lambda _timeout=1.0: runner.job_pid,
        timeout_seconds=60.0,
        upgrade_restart=True,
    )

    assert manager.unit_path.read_text() == old
    assert any(command[:2] == ("launchctl", "kickstart") for command in runner.commands)
    assert not any(command[:2] == ("launchctl", "bootout") for command in runner.commands)


def test_upgrade_kickstarts_when_no_recovery_budget_remains(tmp_path: Path) -> None:
    runner = PriorityLaunchd()
    manager, old = priority_manager(tmp_path, runner)

    manager.restart(
        lambda _timeout=1.0: runner.job_pid,
        timeout_seconds=20.0,
        upgrade_restart=True,
    )

    assert manager.unit_path.read_text() == old
    assert any(command[:2] == ("launchctl", "kickstart") for command in runner.commands)
    assert not any(command[:2] == ("launchctl", "bootout") for command in runner.commands)


def test_recovery_waits_for_bootout_and_requires_new_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [100.0]
    monkeypatch.setattr(service_manager.time, "monotonic", lambda: clock[0])
    runner = PriorityLaunchd(unload_polls=4)
    manager, old = priority_manager(
        tmp_path, runner, sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    original_unload = manager._unload
    failed_once = True

    def fail_after_bootout(*, deadline=None):
        nonlocal failed_once
        if failed_once:
            failed_once = False
            runner(("launchctl", "bootout", "gui/501/com.hyprial.mobe.daemon"))
            raise ServiceCommandError("bootout interrupted", reason="manager-command-timeout")
        original_unload(deadline=deadline)

    manager._unload = fail_after_bootout

    with pytest.raises(ServiceCommandError) as raised:
        manager.restart(
            lambda _timeout=1.0: runner.job_pid,
            timeout_seconds=31.0,
            upgrade_restart=True,
        )

    assert "old service was restored and is running" in str(raised.value)
    assert manager.unit_path.read_text() == old
    assert runner.loaded is True
    assert runner.job_pid != 5252


def test_recovery_uses_its_own_deadline_after_outer_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [100.0]
    monkeypatch.setattr(service_manager.time, "monotonic", lambda: clock[0])
    runner = PriorityLaunchd(unload_polls=476)
    manager, old = priority_manager(
        tmp_path, runner, sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    manager.parent_pid = lambda _pid: 1
    monkeypatch.setattr(launchd_priority.os, "environ", {})
    original_unload = manager._unload
    failed_once = True

    def fail_after_bootout(*, deadline=None):
        nonlocal failed_once
        if failed_once:
            failed_once = False
            runner(("launchctl", "bootout", "gui/501/com.hyprial.mobe.daemon"))
            clock[0] += 2.0
            raise ServiceCommandError("bootout interrupted", reason="manager-command-timeout")
        original_unload(deadline=deadline)

    manager._unload = fail_after_bootout

    with pytest.raises(ServiceCommandError) as raised:
        manager.restart(
            lambda _timeout=1.0: runner.job_pid,
            timeout_seconds=120.0,
            upgrade_restart=True,
        )

    assert "old service was restored and is running" in str(raised.value)
    assert manager.unit_path.read_text() == old
    assert runner.loaded is True
    assert runner.job_pid != 5252
    assert clock[0] > 220.0


def test_recovery_ignores_repeated_bootout_while_job_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [100.0]
    monkeypatch.setattr(service_manager.time, "monotonic", lambda: clock[0])
    runner = PriorityLaunchd(unload_polls=4, second_bootout_failure=True)
    manager, old = priority_manager(
        tmp_path, runner, sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    original_unload = manager._unload
    failed_once = True

    def fail_after_bootout(*, deadline=None):
        nonlocal failed_once
        if failed_once:
            failed_once = False
            runner(("launchctl", "bootout", "gui/501/com.hyprial.mobe.daemon"))
            raise ServiceCommandError("bootout interrupted", reason="manager-command-timeout")
        original_unload(deadline=deadline)

    manager._unload = fail_after_bootout

    with pytest.raises(ServiceCommandError) as raised:
        manager.restart(
            lambda _timeout=1.0: runner.job_pid,
            timeout_seconds=60.0,
            upgrade_restart=True,
        )

    assert "old service was restored and is running" in str(raised.value)
    assert manager.unit_path.read_text() == old
    assert runner.loaded is True
    assert runner.job_pid != 5252
    assert runner.bootout_calls == 2


def test_unknown_parent_lookup_refuses_priority_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = PriorityLaunchd()
    manager, old = priority_manager(tmp_path, runner)
    manager.parent_pid = lambda _pid: None
    monkeypatch.setattr(service_manager.os, "getpid", lambda: 6000)

    manager.restart(
        lambda _timeout=1.0: runner.job_pid,
        timeout_seconds=60.0,
        upgrade_restart=True,
    )

    assert manager.unit_path.read_text() == old
    assert any(command[:2] == ("launchctl", "kickstart") for command in runner.commands)
    assert not any(command[:2] == ("launchctl", "bootout") for command in runner.commands)


def test_reparented_daemon_agent_environment_refuses_priority_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = PriorityLaunchd()
    manager, old = priority_manager(tmp_path, runner)
    monkeypatch.setattr(service_manager.os, "getpid", lambda: 6000)
    projected = project_interactive_environment(
        {
            "MOBE_HOME": str(manager.config.mobe_home.resolve()),
            "HARNESS_STATE_DIR": str(manager.config.state_dir.resolve()),
            "MOBE_AGENT_SESSION": "1",
            "MOBE_MANAGED_WORKER": "1",
            "MOBE_WORKER_ACTOR": "agent:owner:machine:worker",
            "MOBE_SERVICE_MANAGED": "1",
            "MOBE_SERVICE_MANAGER": "launchd",
            "MOBE_SERVICE_UNIT": "com.hyprial.mobe.daemon",
        },
        include_runtime=True,
    )
    monkeypatch.setattr(launchd_priority.os, "environ", projected)
    manager.parent_pid = lambda _pid: 1

    manager.restart(
        lambda _timeout=1.0: runner.job_pid,
        timeout_seconds=60.0,
        upgrade_restart=True,
    )

    assert manager.unit_path.read_text() == old
    assert any(command[:2] == ("launchctl", "kickstart") for command in runner.commands)
    assert not any(command[:2] == ("launchctl", "bootout") for command in runner.commands)


def test_upgrade_refuses_foreign_loaded_plist_before_bootout(
    tmp_path: Path,
) -> None:
    commands: list[tuple[str, ...]] = []
    manager = collision_manager(tmp_path, "launchd", "matching", commands)
    before = snapshot(manager.config.home)

    with pytest.raises(ServiceOwnershipError):
        manager.restart(
            lambda _timeout=1.0: 5252,
            timeout_seconds=60.0,
            upgrade_restart=True,
        )

    assert mutations(commands) == []
    assert snapshot(manager.config.home) == before


def test_upgrade_leaves_an_unloaded_plist_unchanged(tmp_path: Path) -> None:
    runner = PriorityLaunchd()
    runner.loaded = False
    manager, old = priority_manager(tmp_path, runner)

    observed = manager.restart(
        lambda _timeout=1.0: None,
        timeout_seconds=60.0,
        upgrade_restart=True,
    )

    assert observed.loaded is False
    assert manager.unit_path.read_text() == old
    assert any(command[:2] == ("launchctl", "kickstart") for command in runner.commands)
    assert not any(command[:2] == ("launchctl", "bootout") for command in runner.commands)


def test_systemd_upgrade_restart_does_not_use_launchd_migration(
    tmp_path: Path,
) -> None:
    commands: list[tuple[str, ...]] = []
    job_pid = [5252]

    def runner(command, **_kwargs):  # type: ignore[no-untyped-def]
        command = tuple(command)
        commands.append(command)
        if command[:3] == ("systemctl", "--user", "show"):
            return CompletedProcess(
                command,
                0,
                "LoadState=loaded\nActiveState=active\nSubState=running\n"
                f"MainPID={job_pid[0]}\nFragmentPath={manager.unit_path}\n",
                "",
            )
        if command[:4] == ("systemctl", "--user", "restart", "mobe.service"):
            job_pid[0] += 1
        if command[:2] == ("loginctl", "show-user"):
            return CompletedProcess(command, 0, "yes\n", "")
        return CompletedProcess(command, 0, "", "")

    manager = ServiceManager(
        ServiceConfig(Path("/opt/mobe"), tmp_path, tmp_path / ".mobe", tmp_path / "state"),
        platform="systemd",
        service_home=tmp_path,
        runner=runner,
        uid=501,
        username="owner",
        sleep=lambda _seconds: None,
    )
    manager.unit_path.parent.mkdir(parents=True, mode=0o700)
    manager.unit_path.write_text(manager._rendered())
    manager.unit_path.chmod(0o644)

    observed = manager.restart(
        lambda _timeout=1.0: job_pid[0],
        timeout_seconds=60.0,
        upgrade_restart=True,
    )

    assert observed.supervision == "supervised"
    assert any(command[:4] == ("systemctl", "--user", "restart", "mobe.service") for command in commands)
    assert not any(command[:2] == ("launchctl", "bootout") for command in commands)


def test_sigint_and_sighup_are_redelivered_after_priority_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sighup = getattr(signal, "SIGHUP", None)
    signals = (signal.SIGINT,) if sighup is None else (signal.SIGINT, sighup)
    runner = PriorityLaunchd(bootstrap_failures=1, signals_during_bootout=signals)
    manager, _old = priority_manager(tmp_path, runner)
    manager.parent_pid = lambda _pid: 1
    monkeypatch.setattr(launchd_priority.os, "environ", {})
    delivered: list[int] = []
    monkeypatch.setattr(launchd_priority, "deliver_main_termination", delivered.append)
    previous = {signum: signal.getsignal(signum) for signum in signals}

    with pytest.raises(ServiceCommandError):
        manager.restart(
            lambda _timeout=1.0: runner.job_pid,
            timeout_seconds=60.0,
            upgrade_restart=True,
        )

    assert delivered == [signal.SIGINT]
    assert {signum: signal.getsignal(signum) for signum in signals} == previous


def test_signal_handler_install_failure_refuses_priority_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = PriorityLaunchd()
    manager, old = priority_manager(tmp_path, runner)
    manager.parent_pid = lambda _pid: 1
    monkeypatch.setattr(launchd_priority.os, "environ", {})
    monkeypatch.setattr(
        launchd_priority.signal,
        "signal",
        lambda *_args: (_ for _ in ()).throw(ValueError("main thread only")),
    )

    manager.restart(
        lambda _timeout=1.0: runner.job_pid,
        timeout_seconds=60.0,
        upgrade_restart=True,
    )

    assert manager.unit_path.read_text() == old
    assert any(command[:2] == ("launchctl", "kickstart") for command in runner.commands)
    assert not any(command[:2] == ("launchctl", "bootout") for command in runner.commands)


def test_bootstrap_timeout_enters_priority_recovery(tmp_path: Path) -> None:
    runner = PriorityLaunchd(bootstrap_timeout=True)
    manager, old = priority_manager(tmp_path, runner)

    with pytest.raises(ServiceCommandError) as raised:
        manager.restart(
            lambda _timeout=1.0: runner.job_pid,
            timeout_seconds=60.0,
            upgrade_restart=True,
        )

    assert "old service was restored and is running" in str(raised.value)
    assert manager.unit_path.read_text() == old
    assert runner.loaded is True
    assert runner.job_pid != 5252


def test_sigterm_is_redelivered_after_priority_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = PriorityLaunchd(bootstrap_failures=1, signal_during_bootout=True)
    manager, _old = priority_manager(tmp_path, runner)
    delivered: list[int] = []
    monkeypatch.setattr(
        launchd_priority,
        "deliver_main_termination",
        delivered.append,
    )
    previous = signal.getsignal(signal.SIGTERM)

    with pytest.raises(ServiceCommandError):
        manager.restart(
            lambda _timeout=1.0: runner.job_pid,
            timeout_seconds=60.0,
            upgrade_restart=True,
        )

    assert delivered == [signal.SIGTERM]
    assert signal.getsignal(signal.SIGTERM) is previous
