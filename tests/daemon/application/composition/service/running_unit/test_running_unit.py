"""#2283: init never rewrites or restarts a running service of this installation.

The unit text carries the proxy variables of the environment that wrote it, so
a terminal and an app opened from Finder render different units.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
import subprocess

import pytest

from mobe.core.app.operations.service import ServiceConfig, ServiceManager

TERMINAL = {
    "HTTP_PROXY": "http://127.0.0.1:7890",
    "HTTPS_PROXY": "http://127.0.0.1:7890",
    "NO_PROXY": "localhost",
}
FINDER: dict[str, str] = {}


class Supervisor:
    """A launchctl/systemctl fake whose job pid changes on every start."""

    def __init__(self, platform: str, unit_path: Path | None = None) -> None:
        self.platform = platform
        self.unit_path = unit_path
        self.loaded = False
        self.starts = 0
        self.commands: list[tuple[str, ...]] = []

    @property
    def pid(self) -> int:
        return 4000 + self.starts

    def __call__(self, command, *, timeout: float | None = None):  # type: ignore[no-untyped-def]
        del timeout
        command = tuple(command)
        self.commands.append(command)
        if self.platform == "launchd":
            return self._launchctl(command)
        return self._systemctl(command)

    def _launchctl(self, command: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        if command[1] == "print" and not self.loaded:
            label = command[2].rsplit("/", 1)[-1]
            message = f'Could not find service "{label}" in domain for user gui: 501'
            return subprocess.CompletedProcess(command, 113, "", message)
        if command[1] == "bootstrap":
            self.loaded, self.starts = True, self.starts + 1
        if command[1] == "bootout":
            self.loaded = False
        output = f"state = running\n\tpid = {self.pid}\n" if self.loaded else ""
        return subprocess.CompletedProcess(command, 0, output, "")

    def _systemctl(self, command: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        if command[0] == "loginctl":
            return subprocess.CompletedProcess(command, 0, "yes\n", "")
        if "enable" in command:
            self.loaded, self.starts = True, self.starts + 1
        if "disable" in command:
            self.loaded = False
        if "show" not in command:
            return subprocess.CompletedProcess(command, 0, "", "")
        output = (
            f"LoadState=loaded\nActiveState=active\nSubState=running\n"
            f"MainPID={self.pid}\nFragmentPath={self.unit_path}\n"
            if self.loaded
            else "LoadState=not-found\nActiveState=inactive\nSubState=dead\nMainPID=0\n"
        )
        return subprocess.CompletedProcess(command, 0, output, "")


def _manager(
    home: Path,
    supervisor: Supervisor,
    environment: Mapping[str, str],
    *,
    executable: str = "/opt/mobe/bin/mobe",
) -> ServiceManager:
    manager = ServiceManager(
        ServiceConfig(
            executable=Path(executable),
            home=home,
            mobe_home=home / ".mobe",
            state_dir=home / "state",
            proxy_env=dict(environment),
        ),
        platform=supervisor.platform,  # type: ignore[arg-type]
        service_home=home,
        runner=supervisor,
        uid=501,
        username="tester",
        sleep=lambda _seconds: None,
    )
    supervisor.unit_path = manager.unit_path
    return manager


@pytest.mark.parametrize("platform", ["launchd", "systemd"])
@pytest.mark.parametrize(
    ("writer", "opener"), [(TERMINAL, FINDER), (FINDER, TERMINAL)]
)
def test_another_environment_keeps_the_running_unit_and_its_pid(
    tmp_path: Path, platform: str, writer: dict[str, str], opener: dict[str, str]
) -> None:
    supervisor = Supervisor(platform)
    first = _manager(tmp_path, supervisor, writer).install(preserve_existing=False)
    manager = _manager(tmp_path, supervisor, opener)
    before = manager.unit_path.read_bytes()

    kept = manager.install(preserve_existing=True)

    assert manager.unit_path.read_bytes() == before
    assert (kept.changed, kept.pid, supervisor.starts) == (False, first.pid, 1)
    assert manager.inspect(serving_pid=first.pid).template_matches is False
    assert manager.inspect(serving_pid=first.pid).supervision == "supervised"


def test_a_template_change_does_not_restart_the_running_service(tmp_path: Path) -> None:
    supervisor = Supervisor("launchd")
    manager = _manager(tmp_path, supervisor, FINDER)
    manager.install(preserve_existing=False)
    older = manager._rendered().replace("<integer>5</integer>", "<integer>9</integer>", 1)
    manager.unit_path.write_text(older, encoding="utf-8")

    assert manager.install(preserve_existing=True).changed is False
    assert manager.unit_path.read_text(encoding="utf-8") == older
    assert supervisor.starts == 1


@pytest.mark.parametrize("platform", ["launchd", "systemd"])
def test_an_unloaded_unit_is_still_rewritten_and_started(
    tmp_path: Path, platform: str
) -> None:
    supervisor = Supervisor(platform)
    _manager(tmp_path, supervisor, TERMINAL).install(preserve_existing=False)
    supervisor.loaded = False
    manager = _manager(tmp_path, supervisor, FINDER)

    installed = manager.install(preserve_existing=True)

    assert (installed.changed, installed.running, supervisor.starts) == (True, True, 2)
    assert manager.unit_path.read_text(encoding="utf-8") == manager._rendered()


@pytest.mark.parametrize("platform", ["launchd", "systemd"])
def test_an_explicit_install_still_rewrites_the_running_unit(
    tmp_path: Path, platform: str
) -> None:
    supervisor = Supervisor(platform)
    _manager(tmp_path, supervisor, TERMINAL).install(preserve_existing=False)
    manager = _manager(tmp_path, supervisor, FINDER)

    assert manager.install(preserve_existing=False).changed is True
    assert manager.unit_path.read_text(encoding="utf-8") == manager._rendered()
    assert supervisor.starts == 2


def test_doctor_fix_still_rewrites_the_running_unit(tmp_path: Path) -> None:
    supervisor = Supervisor("launchd")
    _manager(tmp_path, supervisor, TERMINAL).install(preserve_existing=False)
    manager = _manager(tmp_path, supervisor, FINDER)

    fixed = manager.reconcile(lambda: supervisor.pid, stop_stray=lambda _pid: None)

    assert fixed.template_matches is True
    assert supervisor.starts == 2


@pytest.mark.parametrize("platform", ["launchd", "systemd"])
@pytest.mark.parametrize("field", ["MOBE_HOME", "HARNESS_STATE_DIR", "HOME"])
def test_a_running_unit_for_another_home_is_not_kept(
    tmp_path: Path, platform: str, field: str
) -> None:
    supervisor = Supervisor(platform)
    manager = _manager(tmp_path, supervisor, FINDER)
    manager.install(preserve_existing=False)
    current = {
        "MOBE_HOME": tmp_path / ".mobe",
        "HARNESS_STATE_DIR": tmp_path / "state",
        "HOME": tmp_path,
    }[field].resolve()
    line = (
        f"<key>{field}</key>\n    <string>{current}</string>"
        if platform == "launchd"
        else f'Environment="{field}={current}"'
    )
    text = manager._rendered()
    assert text.count(line) == 1
    manager.unit_path.write_text(
        text.replace(line, line.replace(str(current), f"{current}-old")), encoding="utf-8"
    )

    assert manager.install(preserve_existing=True).changed is True
    assert manager.unit_path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("platform", ["launchd", "systemd"])
def test_a_running_unit_with_another_entry_of_this_installation_is_not_kept(
    tmp_path: Path, platform: str
) -> None:
    directory = tmp_path / "tool" / "bin"
    directory.mkdir(parents=True)
    (directory / "python").write_text("", encoding="utf-8")
    (directory / "python3").symlink_to("python")
    supervisor = Supervisor(platform)
    _manager(
        tmp_path, supervisor, FINDER, executable=str(directory / "python3")
    ).install(preserve_existing=False)
    manager = _manager(tmp_path, supervisor, FINDER, executable=str(directory / "python"))

    assert manager.install(preserve_existing=True).changed is True
    assert manager.unit_path.read_text(encoding="utf-8") == manager._rendered()


@pytest.mark.parametrize("platform", ["launchd", "systemd"])
def test_service_install_records_absolute_uv_path_in_unit(
    tmp_path: Path, platform: str
) -> None:
    uv_bin = tmp_path / "toolcache" / "uv" / "uv"
    uv_bin.parent.mkdir(parents=True)
    uv_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    uv_bin.chmod(0o755)
    detected = ServiceConfig.detect_uv_path({"PATH": str(uv_bin.parent)})
    assert detected == str(uv_bin.resolve())

    supervisor = Supervisor(platform)
    manager = ServiceManager(
        ServiceConfig(
            executable=Path("/opt/mobe/bin/mobe"),
            home=tmp_path,
            mobe_home=tmp_path / ".mobe",
            state_dir=tmp_path / "state",
            proxy_env={},
            uv_path=detected,
        ),
        platform=platform,  # type: ignore[arg-type]
        service_home=tmp_path,
        runner=supervisor,
        uid=501,
        username="tester",
        sleep=lambda _seconds: None,
    )
    supervisor.unit_path = manager.unit_path
    manager.install(preserve_existing=False)
    unit_text = manager.unit_path.read_text(encoding="utf-8")
    if platform == "launchd":
        assert f"<key>MOBE_SERVICE_UV_PATH</key>\n    <string>{detected}</string>" in unit_text
    else:
        assert f'Environment="MOBE_SERVICE_UV_PATH={detected}"' in unit_text


@pytest.mark.parametrize("platform", ["launchd", "systemd"])
def test_existing_service_without_uv_path_is_not_rewritten_only_for_uv_path(
    tmp_path: Path, platform: str
) -> None:
    supervisor = Supervisor(platform)
    without_uv = _manager(tmp_path, supervisor, FINDER)
    first = without_uv.install(preserve_existing=False)
    before_bytes = without_uv.unit_path.read_bytes()

    with_uv = ServiceManager(
        ServiceConfig(
            executable=Path("/opt/mobe/bin/mobe"),
            home=tmp_path,
            mobe_home=tmp_path / ".mobe",
            state_dir=tmp_path / "state",
            proxy_env={},
            uv_path="/opt/custom/bin/uv",
        ),
        platform=platform,  # type: ignore[arg-type]
        service_home=tmp_path,
        runner=supervisor,
        uid=501,
        username="tester",
        sleep=lambda _seconds: None,
    )
    supervisor.unit_path = with_uv.unit_path

    inspected = with_uv.inspect(serving_pid=first.pid)
    assert inspected.template_matches is True
    assert inspected.supervision == "supervised"

    kept_running = with_uv.install(preserve_existing=True)
    assert kept_running.changed is False
    assert with_uv.unit_path.read_bytes() == before_bytes
    assert supervisor.starts == 1

    reconciled = with_uv.reconcile(lambda: first.pid, stop_stray=lambda _pid: None)
    assert reconciled.template_matches is True
    assert with_uv.unit_path.read_bytes() == before_bytes
    assert supervisor.starts == 1

    supervisor.loaded = False
    kept_stopped = with_uv.install(preserve_existing=True)
    assert with_uv.unit_path.read_bytes() == before_bytes
    assert kept_stopped.loaded is True
    assert supervisor.starts == 2

    explicit = with_uv.install(preserve_existing=False)
    assert explicit.changed is True
    assert "/opt/custom/bin/uv" in with_uv.unit_path.read_text(encoding="utf-8")
