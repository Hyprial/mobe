from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from mobe.core.app.operations.service import (
    ServiceConfig,
    ServiceManager,
    ServiceOwnershipError,
    ServiceTemplates,
    ServiceUnitPathError,
    identity,
)


def _systemd_config(
    tmp_path: Path, state_dir: Path, *, mobe_home: Path | None = None
) -> ServiceConfig:
    """A config whose ``mobe_home`` is ``home`` by default.

    The service manager only manages a home inside the operating home, so a
    test that needs an odd directory under ``mobe_home`` passes ``mobe_home``.
    """

    home = tmp_path / "home"
    return ServiceConfig(
        executable=Path("/opt/mobe/bin/mobe"),
        home=home,
        mobe_home=home / ".mobe" if mobe_home is None else mobe_home,
        state_dir=state_dir,
        path_env="/usr/bin:/bin",
        proxy_env={},
    )


def _log_lines(rendered: str) -> list[str]:
    return [
        line
        for line in rendered.splitlines()
        if line.startswith(("StandardOutput=", "StandardError="))
    ]


class _NotLoaded:
    """A systemd user manager that knows none of this home's units."""

    def __init__(self) -> None:
        self.commands: list[tuple[str, ...]] = []
        self.linger = "yes"

    def __call__(self, command, *, timeout: float | None = None):  # type: ignore[no-untyped-def]
        del timeout
        command = tuple(command)
        self.commands.append(command)
        if command[:3] == ("systemctl", "--user", "show"):
            return subprocess.CompletedProcess(command, 4, "", "not found")
        if command[:2] == ("loginctl", "show-user"):
            return subprocess.CompletedProcess(command, 0, f"{self.linger}\n", "")
        return subprocess.CompletedProcess(command, 0, "", "")


def _quoted_log_unit(config: ServiceConfig) -> str:
    """The unit an earlier release installed for ``config``: quoted log paths.

    It is attributable (same program and unit mark) but differs from what the
    current renderer writes. It is built from ``identity`` rather than by
    rendering, so it also exists for a config the renderer now refuses.
    """

    state_dir = config.state_dir.resolve()
    return (
        "[Unit]\nDescription=mobe daemon\n\n[Service]\nType=simple\n"
        f'ExecStart="{identity.program_path(config)}" {" ".join(config.daemon_args)}\n'
        'Environment="MOBE_SERVICE_MANAGED=1"\n'
        'Environment="MOBE_SERVICE_MANAGER=systemd"\n'
        f'Environment="MOBE_SERVICE_UNIT={identity.systemd_unit(config)}"\n'
        "Restart=always\n"
        f'StandardOutput=append:"{state_dir / "daemon-service.stdout.log"}"\n'
        f'StandardError=append:"{state_dir / "daemon-service.stderr.log"}"\n'
        "\n[Install]\nWantedBy=default.target\n"
    )


def _manager_with_unit(
    config: ServiceConfig, home: Path, runner: _NotLoaded, *, unit_text: str
) -> ServiceManager:
    manager = ServiceManager(
        config,
        platform="systemd",
        service_home=home,
        runner=runner,
        username="tester",
        sleep=lambda _seconds: None,
    )
    manager.unit_path.parent.mkdir(parents=True, mode=0o700)
    manager.unit_path.write_text(unit_text, encoding="utf-8")
    manager.unit_path.chmod(0o644)
    return manager


def _unrenderable(tmp_path: Path) -> tuple[ServiceConfig, Path, Path]:
    """A config whose resolved log path contains a line break."""

    home = tmp_path / "home"
    state_dir = home / "bad\nhome" / ".mobe" / "state"
    state_dir.mkdir(parents=True)
    return (
        _systemd_config(tmp_path, state_dir, mobe_home=state_dir.parent),
        home,
        state_dir,
    )


def test_systemd_log_paths_are_not_quoted(tmp_path: Path) -> None:
    """systemd treats quotes as part of the path and refuses it as not absolute.

    A real systemd --user (255) logged ``StandardOutput= path is not
    absolute`` at every load, dropped both settings and wrote no log file.
    """

    state_dir = tmp_path / "home" / ".mobe" / "state"
    rendered = ServiceTemplates().render_systemd(_systemd_config(tmp_path, state_dir))

    assert _log_lines(rendered) == [
        f"StandardOutput=append:{state_dir.resolve() / 'daemon-service.stdout.log'}",
        f"StandardError=append:{state_dir.resolve() / 'daemon-service.stderr.log'}",
    ]


def test_systemd_log_path_with_a_space_is_written_unquoted(tmp_path: Path) -> None:
    """A path's own spaces and ampersands are literal to ``append:``."""

    state_dir = tmp_path / "home dir & co" / ".mobe" / "state"
    rendered = ServiceTemplates().render_systemd(_systemd_config(tmp_path, state_dir))

    assert _log_lines(rendered)[0] == (
        f"StandardOutput=append:{state_dir.resolve() / 'daemon-service.stdout.log'}"
    )
    assert '"' not in _log_lines(rendered)[0]


@pytest.mark.parametrize(
    "specifier",
    ["%n", "%h", "%r", "%q", "%t", "%v", "%z"],
)
def test_systemd_log_path_escapes_percent_as_its_own_literal(
    tmp_path: Path, specifier: str
) -> None:
    """``%`` starts a specifier in this setting; ``%%`` is the literal percent.

    Unescaped, a known specifier expands to another path (the log then goes to
    a file nobody reads) and an unknown one makes systemd drop the setting.
    """

    state_dir = tmp_path / "home" / "100% dir" / f".mobe-{specifier}" / "state"
    rendered = ServiceTemplates().render_systemd(_systemd_config(tmp_path, state_dir))
    expected = str((state_dir / "daemon-service.stdout.log").resolve()).replace(
        "%", "%%"
    )

    assert _log_lines(rendered)[0] == f"StandardOutput=append:{expected}"
    assert _log_lines(rendered)[1] == (
        f"StandardError=append:{str((state_dir / 'daemon-service.stderr.log').resolve()).replace('%', '%%')}"
    )


def test_systemd_percent_escape_applies_only_to_log_paths(tmp_path: Path) -> None:
    """The environment lines keep their own quoting; only ``append:`` changed."""

    state_dir = tmp_path / "home" / "100%" / ".mobe" / "state"
    rendered = ServiceTemplates().render_systemd(_systemd_config(tmp_path, state_dir))

    assert 'Environment="MOBE_HOME=' in rendered
    assert _log_lines(rendered)[0].count("%%") == 1
    assert rendered.count('append:"') == 0


@pytest.mark.parametrize("break_char", ["\n", "\r"])
def test_systemd_log_path_refuses_a_line_break(tmp_path: Path, break_char: str) -> None:
    """A line break splits the directive, so systemd reads a second, bogus line.

    Measured on systemd 255 for ``\\n``: the path after the break became its
    own line and the manager logged ``Missing '=', ignoring line``. ``\\r`` is
    the same line terminator in systemd's ``read_line`` (read from source, not
    run), so it is refused on the same ground.
    """

    state_dir = tmp_path / "home" / f"line{break_char}break" / ".mobe" / "state"

    with pytest.raises(ServiceUnitPathError) as refused:
        ServiceTemplates().render_systemd(_systemd_config(tmp_path, state_dir))

    assert refused.value.reason == "service-log-path-unrepresentable"
    assert "StandardOutput" in str(refused.value)
    assert "line" in str(refused.value)


@pytest.mark.parametrize(
    "directory",
    [" leading", "trailing ", "trailing\t", "mid dle", "tab\there"],
)
def test_systemd_log_path_keeps_whitespace_inside_a_component_literal(
    tmp_path: Path, directory: str
) -> None:
    """Whitespace inside the path is literal to ``append:`` and stays unquoted.

    The rendered log path is always absolute and ends in the fixed file name
    ``daemon-service.<stream>.log``, so whitespace can only sit inside a
    component, where systemd writes exactly the named file (measured on 255).
    """

    state_dir = tmp_path / "home" / directory / ".mobe" / "state"
    rendered = ServiceTemplates().render_systemd(_systemd_config(tmp_path, state_dir))
    line = _log_lines(rendered)[0]

    assert line == (
        f"StandardOutput=append:{state_dir.resolve() / 'daemon-service.stdout.log'}"
    )
    assert line == line.strip(" \t")


def test_systemd_log_path_refuses_non_utf8_bytes() -> None:
    """systemd drops the whole assignment for a string that is not UTF-8 clean.

    Measured on systemd 255: ``String is not UTF-8 clean, ignoring
    assignment``. Such a path reaches Python as surrogate escapes (how the OS
    reports those bytes), and only ``utf-8`` rejects them, so ``encode`` is the
    test. The fixed renderer is exercised directly because macOS refuses to
    create a directory with that name.
    """

    raw = "/home/bad\udcffname/.mobe/state/daemon-service.stdout.log"

    with pytest.raises(ServiceUnitPathError) as refused:
        ServiceTemplates._systemd_append_path("StandardOutput", Path(raw))

    assert refused.value.reason == "service-log-path-unrepresentable"
    assert "StandardOutput" in str(refused.value)
    assert "\\udcff" in str(refused.value)


def test_systemd_install_leaves_no_unit_for_an_unrepresentable_log_path(
    tmp_path: Path,
) -> None:
    """Failing closed: no unit file and no linger change.

    ``install`` renders before it enables lingering, so the refusal leaves
    the machine as it was apart from read-only probes.
    """

    config, home, _state_dir = _unrenderable(tmp_path)
    runner = _NotLoaded()
    runner.linger = "no"
    manager = ServiceManager(
        config,
        platform="systemd",
        service_home=home,
        runner=runner,
        username="tester",
    )

    with pytest.raises(ServiceUnitPathError):
        manager.install()

    assert manager.unit_path.exists() is False
    assert ("loginctl", "enable-linger", "tester") not in runner.commands
    assert not [c for c in runner.commands if "daemon-reload" in c]


def test_systemd_inspect_reports_an_unrenderable_unit_as_drift(tmp_path: Path) -> None:
    """Read-only inspection keeps answering; it does not raise.

    ``daemon start`` and ``daemon stop`` ask whether an attributable unit is
    installed. Raising here would read as "no supervisor" and make them spawn
    a detached daemon beside a unit that is in fact installed and loaded.
    """

    config, home, _state_dir = _unrenderable(tmp_path)

    class Loaded(_NotLoaded):
        def __call__(self, command, *, timeout: float | None = None):  # type: ignore[no-untyped-def]
            del timeout
            command = tuple(command)
            self.commands.append(command)
            if command[:3] == ("systemctl", "--user", "show"):
                return subprocess.CompletedProcess(
                    command,
                    0,
                    "LoadState=loaded\nActiveState=active\nSubState=running\n"
                    "MainPID=5252\n",
                    "",
                )
            if command[:2] == ("loginctl", "show-user"):
                return subprocess.CompletedProcess(command, 0, "yes\n", "")
            return subprocess.CompletedProcess(command, 0, "", "")

    manager = _manager_with_unit(
        config, home, Loaded(), unit_text=_quoted_log_unit(config)
    )

    status = manager.inspect(serving_pid=5252)

    assert status.installed is True
    assert status.attributed is True
    assert status.template_matches is False
    assert status.supervision == "supervised"


def test_systemd_reconcile_refuses_before_stopping_the_daemon(tmp_path: Path) -> None:
    """``doctor --fix`` must not stop a daemon it then cannot re-supervise.

    The repair of a template mismatch ends in ``install``, so an unrenderable
    log path has to be refused before the stray daemon is stopped.
    """

    config, home, _state_dir = _unrenderable(tmp_path)
    runner = _NotLoaded()
    manager = _manager_with_unit(
        config, home, runner, unit_text=_quoted_log_unit(config)
    )
    stops: list[int] = []
    before = manager.unit_path.read_text(encoding="utf-8")
    assert manager.inspect(serving_pid=9001).template_matches is False

    with pytest.raises(ServiceUnitPathError) as refused:
        manager.reconcile(lambda: 9001, stop_stray=stops.append)

    assert refused.value.reason == "service-log-path-unrepresentable"
    assert stops == []
    assert manager.unit_path.read_text(encoding="utf-8") == before
    assert not list(manager.unit_path.parent.glob("*.backup.*"))
    assert not [c for c in runner.commands if "stop" in c or "disable" in c]


@pytest.mark.parametrize("unrenderable", [False, True])
def test_systemd_reconcile_never_stops_a_daemon_of_a_loaded_unit_whose_file_is_gone(
    tmp_path: Path, unrenderable: bool
) -> None:
    """The one ``reconcile`` state the template guard does not cover.

    The unit file was deleted while the unit is still loaded. It cannot be
    attributed, so ``reconcile`` refuses on ownership before it stops anything,
    whether or not the log path could be rendered. This pins the order that
    keeps the template guard sufficient: ownership refusal, then stray stop.
    """

    if unrenderable:
        config, home, _state_dir = _unrenderable(tmp_path)
    else:
        home = tmp_path / "home"
        state_dir = home / ".mobe" / "state"
        state_dir.mkdir(parents=True)
        config = _systemd_config(tmp_path, state_dir)
    runner = _LoadedSystemd(identity.systemd_unit(config))
    manager = _manager_with_unit(
        config, home, runner, unit_text=_quoted_log_unit(config)
    )
    manager.unit_path.unlink()
    before = manager.inspect(serving_pid=5252)
    assert (before.installed, before.loaded, before.attributed) == (False, True, False)
    stops: list[int] = []

    with pytest.raises(ServiceOwnershipError) as refused:
        manager.reconcile(lambda: 5252, stop_stray=stops.append)

    assert refused.value.reason == "supervisor-file-missing"
    assert stops == []
    assert not manager.unit_path.exists()
    assert not [c for c in runner.commands if "stop" in c or "disable" in c]


def test_systemd_repair_rewrites_a_unit_whose_log_paths_were_quoted(
    tmp_path: Path,
) -> None:
    """An installed unit from an earlier release is drift, and repair fixes it.

    The old text is attributable (same ExecStart and unit mark), so it is not
    foreign: ``inspect`` reports the template mismatch and ``reconcile``
    replaces it after taking a backup.
    """

    home = tmp_path / "home"
    state_dir = home / ".mobe" / "state"
    state_dir.mkdir(parents=True)
    config = _systemd_config(tmp_path, state_dir)
    runner = _NotLoaded()
    manager = _manager_with_unit(
        config, home, runner, unit_text=_quoted_log_unit(config)
    )
    current = ServiceTemplates().render_systemd(config)
    assert manager.unit_path.read_text(encoding="utf-8") != current

    inspected = manager.inspect(serving_pid=None)

    assert inspected.attributed is True
    assert inspected.template_matches is False

    fixed = manager.reconcile(lambda: None, stop_stray=lambda _pid: None)

    assert fixed.template_matches is True
    assert manager.unit_path.read_text(encoding="utf-8") == current
    assert 'append:"' not in manager.unit_path.read_text(encoding="utf-8")
    backups = list(manager.unit_path.parent.glob(manager.unit_path.name + ".backup.*"))
    assert len(backups) == 1
    assert 'append:"' in backups[0].read_text(encoding="utf-8")


def test_install_reports_an_unrenderable_path_as_a_manager_failure_with_its_reason(
    tmp_path: Path,
) -> None:
    """The CLI surface keeps its published code and carries the typed reason.

    ``ServiceUnitPathError`` is a ``RuntimeError`` with a ``reason``, so the
    existing ``_run_service`` mapping reports ``SERVICE_MANAGER_FAILED`` and
    ``reason = service-log-path-unrepresentable``; no new error code is
    published. It is not an ownership refusal: the unit file is not foreign.
    """

    from mobe.cli.commands.daemon.service import _manager_failure_reason

    config, home, _state_dir = _unrenderable(tmp_path)
    manager = ServiceManager(
        config,
        platform="systemd",
        service_home=home,
        runner=_NotLoaded(),
        username="tester",
    )

    with pytest.raises(ServiceUnitPathError) as refused:
        manager.install()

    error = refused.value
    assert isinstance(error, RuntimeError)
    assert not isinstance(error, ServiceOwnershipError)
    assert _manager_failure_reason(error) == "service-log-path-unrepresentable"


def test_daemon_start_autoinstall_survives_an_unrenderable_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An auto-install that cannot render degrades to a detached daemon.

    ``_attempt_service_autoinstall`` treats every manager ``RuntimeError`` as
    non-fatal by design (one notice, detached fallback), so the typed refusal
    must keep that shape instead of aborting the start.
    """

    from mobe.cli.commands.common import daemon_start
    from mobe.cli.commands.daemon import service as daemon_service

    config, home, _state_dir = _unrenderable(tmp_path)
    manager = ServiceManager(
        config,
        platform="systemd",
        service_home=home,
        runner=_NotLoaded(),
        username="tester",
    )
    notices: list[str] = []
    monkeypatch.setattr(daemon_service, "_service_manager", lambda: manager)
    monkeypatch.setattr(daemon_start, "notice", notices.append)
    real_supervisor_calls: list[int] = []

    def forbidden_supervisor_lookup() -> None:
        real_supervisor_calls.append(1)
        raise AssertionError("the real supervisor lookup must not run")

    monkeypatch.setattr(
        daemon_service, "installed_supervisor", forbidden_supervisor_lookup
    )

    assert daemon_start._attempt_service_autoinstall(None) is None

    assert real_supervisor_calls == []

    assert len(notices) == 1
    assert "service-log-path-unrepresentable" in notices[0]
    assert "mobe daemon service install" in notices[0]


class _LoadedSystemd(_NotLoaded):
    """A user manager with this home's unit loaded and running.

    ``enable --now`` / ``disable --now`` / ``stop`` change ``loaded`` the way
    the real manager would, so the recorded command order can be asserted.
    """

    def __init__(self, unit: str) -> None:
        super().__init__()
        self.unit = unit
        self.loaded = True

    def __call__(self, command, *, timeout: float | None = None):  # type: ignore[no-untyped-def]
        del timeout
        command = tuple(command)
        self.commands.append(command)
        if command[:3] == ("systemctl", "--user", "show"):
            if not self.loaded:
                return subprocess.CompletedProcess(command, 4, "", "not found")
            return subprocess.CompletedProcess(
                command,
                0,
                "LoadState=loaded\nActiveState=active\nSubState=running\nMainPID=5252\n",
                "",
            )
        if command[:2] == ("loginctl", "show-user"):
            return subprocess.CompletedProcess(command, 0, f"{self.linger}\n", "")
        if command[:2] == ("systemctl", "--user") and command[2:4] == (
            "enable",
            "--now",
        ):
            self.loaded = True
        if command[:2] == ("systemctl", "--user") and command[2:4] == (
            "disable",
            "--now",
        ):
            self.loaded = False
        return subprocess.CompletedProcess(command, 0, "", "")


def test_mobe_init_rewrites_a_loaded_unit_left_by_an_earlier_release(
    tmp_path: Path,
) -> None:
    """The upgrade path that matters: an installed 0.5.5.7 unit, then ``init``.

    An upgrade only restarts through the supervisor and never re-renders the
    unit, and the install script tells the user to run ``mobe init``. That
    ``init`` calls ``install`` over the loaded, attributable unit with quoted
    log paths: it is unloaded, the corrected file replaces it, and it is
    loaded again. The daemon's log files are written from then on.
    """

    home = tmp_path / "home"
    state_dir = home / ".mobe" / "state"
    state_dir.mkdir(parents=True)
    config = _systemd_config(tmp_path, state_dir)
    runner = _LoadedSystemd(identity.systemd_unit(config))
    manager = _manager_with_unit(
        config, home, runner, unit_text=_quoted_log_unit(config)
    )
    runner.loaded = True
    handoffs: list[str] = []

    installed = ServiceManager(
        config,
        platform="systemd",
        service_home=home,
        runner=runner,
        handoff_standalone=lambda: handoffs.append("handoff"),
        username="tester",
    ).install()

    corrected = ServiceTemplates().render_systemd(config)
    assert manager.unit_path.read_text(encoding="utf-8") == corrected
    assert installed.changed is True
    assert installed.loaded is True
    assert 'append:"' not in manager.unit_path.read_text(encoding="utf-8")
    assert ("systemctl", "--user", "daemon-reload") in runner.commands
    assert ("systemctl", "--user", "disable", "--now", runner.unit) in runner.commands
    assert ("systemctl", "--user", "enable", "--now", runner.unit) in runner.commands
    assert runner.commands.index(
        ("systemctl", "--user", "disable", "--now", runner.unit)
    ) < runner.commands.index(("systemctl", "--user", "enable", "--now", runner.unit))
    assert handoffs == []
