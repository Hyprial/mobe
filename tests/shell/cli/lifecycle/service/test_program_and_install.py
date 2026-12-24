"""Launchd acceptance fixes D1/D3/F2 (2026-11-16): program choice, install revert, doctor.

A venv's ``bin/python`` is a symlink to a base CPython shared by every venv
built on it, so program attribution must use the unresolved interpreter.
"""

from __future__ import annotations

import json
import plistlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

import mobe.cli.commands.daemon.service as service_module
from mobe.core.app.operations.service import (
    LAUNCHD_LABEL,
    ServiceConfig,
    ServiceManager,
    ServiceOwnershipError,
)
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.common.services import get_services as _cli_get_services
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)

MODULE_ARGS = ("-m", "mobe.cli", "daemon", "run")


@pytest.fixture
def venvs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    base = tmp_path / "base" / "bin" / "python3.12"
    base.parent.mkdir(parents=True)
    base.write_text("#!stub\n")
    paths: dict[str, Path] = {"base": base}
    for name in ("mine", "foreign"):
        python = tmp_path / name / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.symlink_to(base)
        script = python.parent / "mobe"
        script.write_text(f"#!{python}\nimport sys\n")
        paths[f"{name}-python"] = python
        paths[f"{name}-script"] = script
    monkeypatch.setattr(sys, "executable", str(paths["mine-python"]))
    return paths


def _render(tmp_path: Path, executable: Path, args: tuple[str, ...], platform: str) -> str:
    manager = ServiceManager(
        ServiceConfig(
            executable=executable,
            home=tmp_path / "account",
            mobe_home=tmp_path / "account" / ".mobe",
            state_dir=tmp_path / "state",
            path_env="/usr/bin",
            proxy_env={},
            daemon_args=args,
        ),
        platform=platform,
        service_home=tmp_path / "account",
        uid=501,
    )
    return manager._rendered()


def test_a_foreign_venv_script_first_on_path_is_not_written_into_the_unit(
    monkeypatch: pytest.MonkeyPatch, venvs: dict[str, Path], tmp_path: Path
) -> None:
    monkeypatch.setattr(
        service_module.shutil, "which", lambda name: str(venvs["foreign-script"])
    )

    executable, args = service_module._daemon_program()

    assert (executable, args) == (venvs["mine-python"], MODULE_ARGS)
    systemd = _render(tmp_path, executable, args, "systemd")
    launchd = _render(tmp_path, executable, args, "launchd")
    assert f'ExecStart="{venvs["mine-python"]}" -m mobe.cli daemon run' in systemd
    assert plistlib.loads(launchd.encode())["ProgramArguments"] == [
        str(venvs["mine-python"]),
        *MODULE_ARGS,
    ]
    for rendered in (systemd, launchd):
        assert str(venvs["foreign-script"]) not in rendered
        assert str(venvs["base"]) not in rendered


def test_this_installations_own_console_script_is_accepted(
    monkeypatch: pytest.MonkeyPatch, venvs: dict[str, Path]
) -> None:
    monkeypatch.setattr(
        service_module.shutil, "which", lambda name: str(venvs["mine-script"])
    )

    assert service_module._daemon_program() == (venvs["mine-script"], ("daemon", "run"))


def test_a_symlinked_own_script_resolves_to_the_venv_script(
    monkeypatch: pytest.MonkeyPatch, venvs: dict[str, Path], tmp_path: Path
) -> None:
    link = tmp_path / "local" / "bin" / "mobe"
    link.parent.mkdir(parents=True)
    link.symlink_to(venvs["mine-script"])
    monkeypatch.setattr(service_module.shutil, "which", lambda name: str(link))

    assert service_module._daemon_program() == (venvs["mine-script"], ("daemon", "run"))


def test_own_script_is_accepted_when_the_interpreter_is_reached_through_a_symlinked_directory(
    monkeypatch: pytest.MonkeyPatch, venvs: dict[str, Path], tmp_path: Path
) -> None:
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path / "mine", target_is_directory=True)
    monkeypatch.setattr(sys, "executable", str(alias / "bin" / "python"))
    monkeypatch.setattr(
        service_module.shutil, "which", lambda name: str(venvs["mine-script"])
    )

    executable, args = service_module._daemon_program()

    assert (executable, args) == (venvs["mine-script"], ("daemon", "run"))


def test_own_script_whose_shebang_spells_the_venv_through_a_symlink_is_accepted(
    monkeypatch: pytest.MonkeyPatch, venvs: dict[str, Path], tmp_path: Path
) -> None:
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path / "mine", target_is_directory=True)
    venvs["mine-script"].write_text(f"#!{alias / 'bin' / 'python'}\nimport sys\n")
    monkeypatch.setattr(
        service_module.shutil, "which", lambda name: str(venvs["mine-script"])
    )

    assert service_module._daemon_program() == (venvs["mine-script"], ("daemon", "run"))


def test_a_script_in_the_same_bin_directory_is_this_installations_own(
    monkeypatch: pytest.MonkeyPatch, venvs: dict[str, Path], tmp_path: Path
) -> None:
    venvs["mine-script"].write_text("#!/usr/bin/env mobe-no-such-interpreter\n")
    monkeypatch.setattr(
        service_module.shutil, "which", lambda name: str(venvs["mine-script"])
    )

    assert service_module._daemon_program() == (venvs["mine-script"], ("daemon", "run"))


def test_a_foreign_script_is_still_rejected_through_a_symlinked_directory(
    monkeypatch: pytest.MonkeyPatch, venvs: dict[str, Path], tmp_path: Path
) -> None:
    alias = tmp_path / "foreign-alias"
    alias.symlink_to(tmp_path / "foreign", target_is_directory=True)
    monkeypatch.setattr(
        service_module.shutil, "which", lambda name: str(alias / "bin" / "mobe")
    )

    assert service_module._daemon_program() == (venvs["mine-python"], MODULE_ARGS)


def test_the_interpreter_is_never_resolved_to_the_base_python(
    monkeypatch: pytest.MonkeyPatch, venvs: dict[str, Path]
) -> None:
    monkeypatch.setattr(service_module.shutil, "which", lambda name: None)

    executable, args = service_module._daemon_program()

    assert executable == venvs["mine-python"]
    assert executable != venvs["base"]
    assert args == MODULE_ARGS


@pytest.fixture
def launchd_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, venvs: dict[str, Path]):
    home = tmp_path / "account"
    data = home / "work"
    python = venvs["mine-python"]
    script = venvs["mine-script"]
    script.chmod(0o755)
    venvs["base"].chmod(0o755)
    python.with_name("python3").symlink_to("python")
    script.write_text(f"#!{python.with_name('python3')}\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(service_module, "_service_platform", lambda: "launchd")
    services = SimpleNamespace(_mobe_home=lambda: data, _state_dir=lambda: data / "state")
    monkeypatch.setattr(service_module, "get_services", lambda: services)
    commands = []

    def manager(console):
        monkeypatch.setattr(
            service_module.shutil,
            "which",
            lambda name, **_kwargs: str(script) if (name == "mobe" and console) else None,
        )
        instance = service_module._service_manager()

        def run(command, *, timeout=None):
            commands.append(command[1])
            assert command[1] == "print"
            out = f"path = {instance.unit_path}\nstate = running\n  pid = 1234\n"
            return service_module.subprocess.CompletedProcess(command, 0, out, "")

        instance.runner = run
        return instance

    def prepare(console):
        original = manager(console)
        path = original.unit_path
        path.parent.mkdir(parents=True, mode=0o700)
        path.write_text(original._rendered())
        path.chmod(0o600)
        return path

    return manager, prepare, commands


@pytest.mark.parametrize("console", [True, False])
def test_launchd_reuses_the_registered_entry_when_path_changes(launchd_entries, console):
    manager, prepare, commands = launchd_entries
    path = prepare(console)
    original = path.read_bytes()
    other = manager(not console)
    status = other.inspect(serving_pid=1234)
    assert status.attributed and status.template_matches
    assert status.supervision == "supervised"
    assert not other.install().changed
    assert path.read_bytes() == original
    assert set(commands) == {"print"}


@pytest.mark.parametrize("alternate", ["directory", "sibling"])
def test_launchd_keeps_the_original_entry_spelling(launchd_entries, venvs, monkeypatch, alternate):
    manager, prepare, commands = launchd_entries
    console = alternate == "directory"
    path = prepare(console)
    python = venvs["mine-python"]
    if console:
        alias = python.parent.parent / "alias"
        alias.symlink_to(python.parent, target_is_directory=True)
        python = alias / "python"
    else:
        python = python.with_name("python3")
    monkeypatch.setattr(sys, "executable", str(python))
    other = manager(not console)
    assert not other.install().changed
    assert set(commands) == {"print"}
    assert path.read_bytes() == other._rendered().encode()


@pytest.mark.parametrize("problem", [
    "foreign-script", "foreign-python", "wrong-home", "missing-home", "wrong-label",
    "extra-arg", "override", "missing-script", "symlink", "foreign-shebang", "unsafe",
    "wrong-state", "wrong-account", "non-executable", "unit-symlink",
])
def test_launchd_never_adopts_an_unverified_alternate_entry(launchd_entries, venvs, problem):
    manager, prepare, commands = launchd_entries
    path = prepare(problem != "foreign-python")
    spec = plistlib.loads(path.read_bytes())
    script = venvs["mine-script"]
    if problem == "foreign-script":
        spec["ProgramArguments"][0] = str(venvs["foreign-script"])
    elif problem == "foreign-python":
        spec["ProgramArguments"][0] = str(venvs["foreign-python"])
    elif problem == "wrong-home":
        spec["EnvironmentVariables"]["MOBE_HOME"] += "-other"
    elif problem == "missing-home":
        del spec["EnvironmentVariables"]["MOBE_HOME"]
    elif problem == "wrong-state":
        spec["EnvironmentVariables"]["HARNESS_STATE_DIR"] += "-other"
    elif problem == "wrong-account":
        spec["EnvironmentVariables"]["HOME"] += "-other"
    elif problem == "non-executable":
        script.chmod(0o600)
    elif problem == "unit-symlink":
        path.rename(path.with_suffix(".data"))
        path.symlink_to(path.with_suffix(".data"))
    elif problem == "wrong-label":
        spec["Label"] += ".other"
    elif problem == "extra-arg":
        spec["ProgramArguments"].append("--json")
    elif problem == "override":
        spec["Program"] = str(venvs["foreign-script"])
    elif problem == "missing-script":
        script.unlink()
    elif problem == "symlink":
        script.unlink()
        script.symlink_to(venvs["foreign-script"])
    elif problem == "foreign-shebang":
        script.write_text(f"#!{venvs['foreign-python']}\n")
    elif problem == "unsafe":
        path.chmod(0o666)
    path.write_bytes(plistlib.dumps(spec))
    before = path.read_bytes()
    other = manager(problem == "foreign-python")
    assert not other.inspect(serving_pid=1234).attributed
    with pytest.raises(ServiceOwnershipError):
        other.install()
    assert path.read_bytes() == before
    assert set(commands) == {"print"}


@pytest.fixture
def lost_install(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):  # type: ignore[no-untyped-def]
    services = _cli_get_services()
    monkeypatch.setattr(services, "require_initialized_mobe_home", lambda: tmp_path)
    monkeypatch.setattr(services, "_mobe_home", lambda: tmp_path)
    monkeypatch.setattr(services, "_state_dir", lambda: tmp_path / "state")

    def build(revert):  # type: ignore[no-untyped-def]
        calls: list[str] = []

        def lost(_serving_pid):  # type: ignore[no-untyped-def]
            calls.append("wait")
            return SimpleNamespace(
                platform="launchd",
                unit="com.hyprial.mobe.daemon",
                unit_path=tmp_path / "x.plist",
                installed=True,
                loaded=True,
                running=True,
                pid=4202,
                boot_persistent=None,
                changed=None,
                supervision="lost",
                serving_pid=None,
            )

        manager = SimpleNamespace(
            capture_unit_state=lambda: calls.append("capture") or ("old", True),
            install=lambda **_kwargs: calls.append("install") or SimpleNamespace(changed=True),
            wait_for_custody=lost,
            revert_install=revert,
        )
        monkeypatch.setattr(service_module, "_service_manager", lambda: manager)
        return calls

    return build


@pytest.mark.parametrize(
    ("outcome", "phrase"),
    [
        ("removed", "unloaded and its file removed"),
        ("restored", "previous unit was restored"),
        ("unchanged", "left as it was"),
    ],
)
def test_install_names_what_it_reverted_when_custody_is_lost(
    lost_install, outcome: str, phrase: str
) -> None:
    reverted: list[object] = []
    calls = lost_install(lambda state: reverted.append(state) or outcome)

    result = CliRunner().invoke(
        _cli_root_app, ["daemon", "service", "install", "--yes", "--json"]
    )

    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["code"] == "SERVICE_SUPERVISION_LOST"
    assert phrase in payload["error"]
    assert payload["data"]["install"] == {"supervision": "lost", "reverted": outcome}
    assert calls == ["capture", "install", "wait"]
    assert reverted == [("old", True)]


def test_install_says_so_when_the_revert_itself_fails(lost_install) -> None:
    def revert(_state):  # type: ignore[no-untyped-def]
        raise RuntimeError("bootout refused")

    lost_install(revert)

    result = CliRunner().invoke(
        _cli_root_app, ["daemon", "service", "install", "--yes", "--json"]
    )

    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["code"] == "SERVICE_SUPERVISION_LOST"
    assert "could not be reverted" in payload["error"]
    assert "service uninstall" in payload["error"]
    assert payload["data"]["install"]["reverted"] == "failed"


def _doctor(monkeypatch: pytest.MonkeyPatch, **overrides: object):  # type: ignore[no-untyped-def]
    values = {
        "platform": "launchd",
        "unit": "com.hyprial.mobe.daemon",
        "unit_path": Path("/tmp/x.plist"),
        "installed": True,
        "loaded": False,
        "running": False,
        "pid": None,
        "boot_persistent": None,
        "changed": None,
        "attributed": True,
        "template_matches": True,
        "serving_pid": None,
        "supervision": "lost",
        "relaunch_count": None,
        "last_exit_code": None,
        "ownership_busy": False,
        "ownership_reason": None,
        "backup_path": None,
    }
    values.update(overrides)
    manager = SimpleNamespace(inspect=lambda serving_pid=None: SimpleNamespace(**values))
    monkeypatch.setattr(service_module, "_service_manager", lambda: manager)
    return service_module.daemon_service_doctor_check(serving_pid=None, fix=False)


def test_doctor_does_not_show_a_deliberate_stop_as_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check = _doctor(monkeypatch)

    assert check["status"] == "warn"
    assert check["metrics"]["reason"] == "stopped-on-request"
    assert check["metrics"]["supervision"] == "lost"
    assert check["action"]["command"] == "mobe daemon start"


@pytest.mark.parametrize(
    "overrides",
    [
        {"loaded": True, "running": True, "pid": 4202, "serving_pid": 9001},
        {"loaded": True, "running": False, "relaunch_count": 7},
        {"serving_pid": 9001},
        {"attributed": False},
    ],
    ids=["custody-mismatch", "crash-looping-job", "detached-daemon-beside", "unattributed"],
)
def test_doctor_still_fails_every_other_lost_shape(
    monkeypatch: pytest.MonkeyPatch, overrides: dict[str, object]
) -> None:
    assert _doctor(monkeypatch, **overrides)["status"] == "fail"


def test_doctor_fix_repairs_an_older_module_entry_unit_that_also_drifted(
    launchd_entries, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #1453: a module-entry unit written by an earlier build, before the
    proxy keys were rendered, seen by a console-entry CLI (the 0.5.6.2 field case).
    It is mobe's own: inspect attributes it, and `mobe doctor --fix` backs it up,
    rewrites it and reloads it, so the daemon restarts on the installed build.
    The supervisor restart that the upgrade apply path uses is not refused either."""

    manager, prepare, _commands = launchd_entries
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"):
        monkeypatch.delenv(key, raising=False)
    path = prepare(False)
    older = path.read_bytes()
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost,::1")
    cli = manager(True)
    state = {"loaded": True, "pid": 1234}
    calls: list[str] = []

    def launchctl(command, *, timeout=None):  # type: ignore[no-untyped-def]
        verb = command[1]
        calls.append(verb)
        if verb == "bootout":
            state.update(loaded=False, pid=None)
        elif verb == "bootstrap":
            state.update(loaded=True, pid=5678)
        elif verb == "kickstart":
            state.update(pid=2345)
        if verb != "print":
            return service_module.subprocess.CompletedProcess(command, 0, "", "")
        if not state["loaded"]:
            label = command[2].rsplit("/", 1)[1]
            missing = f'Could not find service "{label}" in domain for user gui: {cli.uid}'
            return service_module.subprocess.CompletedProcess(command, 113, "", missing)
        out = f"path = {cli.unit_path}\nstate = running\n  pid = {state['pid']}\n"
        return service_module.subprocess.CompletedProcess(command, 0, out, "")

    cli.runner = launchctl
    cli.await_startup = None
    cli.sleep = lambda _seconds: None

    before = cli.inspect(serving_pid=1234)
    assert before.attributed is True
    assert before.template_matches is False
    assert before.ownership_reason is None
    restarted = cli.restart(lambda *_a: state["pid"])
    assert restarted.supervision == "supervised" and restarted.pid == 2345
    assert "kickstart" in calls
    calls.clear()

    monkeypatch.setattr(service_module, "_service_manager", lambda: cli)
    monkeypatch.setattr(service_module, "_serving_daemon_pid", lambda *_a: state["pid"])
    monkeypatch.setattr(service_module, "_stop_stray_daemon", lambda pid: calls.append(f"stop:{pid}"))

    check = service_module.daemon_service_doctor_check(serving_pid=state["pid"], fix=True)

    assert check is not None and check["status"] == "ok", check
    metrics = check["metrics"]
    assert metrics["attributed"] and metrics["templateMatches"]
    assert metrics["supervision"] == "supervised"
    assert metrics["servingPid"] == 5678
    assert Path(metrics["backupPath"]).read_bytes() == older
    assert path.read_bytes() == cli._rendered().encode()
    assert plistlib.loads(path.read_bytes())["ProgramArguments"][1:] == list(MODULE_ARGS)
    assert "NO_PROXY" in plistlib.loads(path.read_bytes())["EnvironmentVariables"]
    assert [call for call in calls if call != "print"] == ["bootout", "bootstrap"]


UNIT = Path(f"/agents/LaunchAgents/{LAUNCHD_LABEL}.plist")
REREGISTER = (
    f"`launchctl bootout gui/$(id -u)/{LAUNCHD_LABEL}`, move the file out of "
    "/agents/LaunchAgents, then run `mobe daemon service install --yes`"
)


def test_doctor_fix_refusing_an_unattributed_unit_prints_the_reregistration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise ServiceOwnershipError(f"refusing to modify foreign or unsafe service file {UNIT}")

    manager = SimpleNamespace(platform="launchd", unit_path=UNIT, reconcile=refuse)
    monkeypatch.setattr(service_module, "_service_manager", lambda: manager)

    check = service_module.daemon_service_doctor_check(serving_pid=None, fix=True)

    assert check is not None and check["status"] == "fail"
    assert check["metrics"] == {"reason": "service-file-unattributed"}
    assert REREGISTER in check["action"]["description"]


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        (None, REREGISTER),
        ("unit-permissions-unsafe", "Fix the file's owner and permissions"),
    ],
)
def test_restart_refusal_names_the_file_the_reason_and_the_next_step(
    monkeypatch: pytest.MonkeyPatch, reason: str | None, expected: str
) -> None:
    status = SimpleNamespace(
        platform="launchd", unit=LAUNCHD_LABEL, unit_path=UNIT,
        installed=True, loaded=True, running=True, pid=4202, boot_persistent=None,
        changed=None, attributed=False, template_matches=False, serving_pid=4202,
        supervision="lost", ownership_reason=reason,
    )
    manager = SimpleNamespace(inspect=lambda serving_pid=None: status)
    monkeypatch.setattr(service_module, "_service_manager", lambda: manager)

    with pytest.raises(_cli_get_services().CliError) as refused:
        service_module.restart_supervised_daemon(4202)

    assert refused.value.code == "SERVICE_OWNERSHIP_REFUSED"
    message = str(refused.value)
    assert message.startswith("refusing to restart through an unattributed or unsafe")
    assert str(UNIT) in message and (reason or "service-file-unattributed") in message
    assert expected in message


@pytest.mark.parametrize(("action", "change"), [
    ("install", "writes and loads"), ("uninstall", "unloads and removes"),
])
def test_a_missing_yes_says_what_would_change_and_how_to_confirm(
    monkeypatch: pytest.MonkeyPatch, action: str, change: str
) -> None:
    monkeypatch.setattr(
        service_module, "_service_manager", lambda: SimpleNamespace(unit_path=UNIT)
    )

    result = CliRunner().invoke(_cli_root_app, ["daemon", "service", action, "--json"])

    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["code"] == "CONFIRMATION_REQUIRED"
    assert f"{change} the per-user supervisor unit {UNIT}" in payload["error"]
    assert f"`mobe daemon service {action} --yes`" in payload["error"]


def test_service_manager_records_detected_uv_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    uv_bin = tmp_path / "custom-uv" / "uv"
    uv_bin.parent.mkdir(parents=True)
    uv_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    uv_bin.chmod(0o755)
    monkeypatch.setenv("PATH", str(uv_bin.parent))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    captured: dict[str, object] = {}

    class FakeManager:
        def __init__(self, config, **kwargs):
            captured["config"] = config
            captured["kwargs"] = kwargs

    monkeypatch.setattr("mobe.daemon.ServiceManager", FakeManager)
    monkeypatch.setattr(service_module, "_service_platform", lambda: "systemd")
    services = SimpleNamespace(
        _mobe_home=lambda: tmp_path / ".mobe",
        _state_dir=lambda: tmp_path / "state",
    )
    monkeypatch.setattr(service_module, "get_services", lambda: services)
    monkeypatch.setattr(
        service_module,
        "_daemon_program",
        lambda: (Path("/opt/python"), ("-m", "mobe.cli", "daemon", "run")),
    )

    service_module._service_manager()

    config = captured["config"]
    assert getattr(config, "uv_path") == str(uv_bin)
