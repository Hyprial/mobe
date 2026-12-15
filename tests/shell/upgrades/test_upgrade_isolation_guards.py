"""Acceptance tests for the upgrade isolation guards.

Owner 2026-12-10: only a script install (install.sh / install.ps1) upgrades
itself.  The guards, in firing order:

1. autoUpgrade switch -> for a script install it is on unless the home's
   ``settings.json`` says ``false``; for a developer install it is always off.
   An off switch makes the daemon scheduler record ``autoupdate.run.skipped``
   (reason ``disabled``) without spawning the upgrade child, and the hidden
   ``autoupdate run`` child entry point skips the same way.
2. install kind -> a developer install (package index, VCS, editable or a
   local wheel the installer receipt does not name) is reported and skipped
   before any channel probe (see test_package_index_upgrade.py).
3. tool-dir backstop -> the single ``uv tool install`` call site refuses
   unless THIS process's ``sys.prefix`` lives inside the directory uv is
   about to write (``UPGRADE_TOOL_DIR_MISMATCH``).

None of these tests may invoke a real ``uv`` or a real ``mobe daemon
upgrade``: every ``uv`` on PATH is a shim confined to the fake HOME, and the
channel (manifest, download, receipt) is faked by ``fake_script_channel``.
"""

from __future__ import annotations
from tests.support.runtime._owned_applications import owned_applications as owned_applications

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest


import mobe.core.app.updates as updates
from mobe.core.app.autoupdate import LOG_FILENAME, InProcessAutoUpdateScheduler
from mobe.kernel import ipc_errors
from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies as _deep_module_daemon_dependencies
from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.common.services import get_services as _cli_get_services
import mobe.cli.commands.upgrade.autoupdate as _cli_owner_1
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)
from tests.support.upgrade_channel import fake_script_channel, fake_uv_tool_install, wheel_name


def _as_install_kind(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    """Make the scheduler's own install-kind read answer ``kind``."""

    monkeypatch.setattr(updates.installation, "current_install_kind", lambda environ=None: kind)


def _install_fake_uv(shim_dir: Path, fake_home: Path) -> None:
    """Put a PATH-fronted fake ``uv`` shim into ``shim_dir``.

    The shim mirrors the real uv semantics this guard relies on (measured
    read-only on uv 0.11.7): ``uv tool dir`` is a pure read that prints the
    tool directory and touches nothing; every other invocation simulates a
    tool install by writing ``INSTALLED`` under the FAKE home's global tool
    directory.  All argv is appended to a log next to the fake home, so the
    tests can assert "shim was (not) called" with the exact argv shape.
    """

    tools_dir = fake_home / ".local" / "share" / "uv" / "tools"
    shim = shim_dir / "uv"
    shim.write_text(
        "\n".join(
            [
                "#!/bin/sh",
                "# fake uv for guard acceptance tests (au-iso); never",
                "# touches anything outside the fake HOME.",
                f'TOOLS_DIR="{tools_dir}"',
                f'ARGV_LOG="{fake_home}/uv-shim-argv.log"',
                'printf "%s\\n" "$*" >> "$ARGV_LOG"',
                'if [ "$1" = "tool" ] && [ "$2" = "dir" ]; then',
                "    # Real uv tool dir is a pure read (verified: no mkdir).",
                '    printf "%s\\n" "$TOOLS_DIR"',
                "    exit 0",
                "fi",
                'mkdir -p "$TOOLS_DIR/mobe"',
                'echo fake-uv > "$TOOLS_DIR/mobe/INSTALLED"',
                'printf "installed by fake uv\\n"',
                "exit 0",
            ]
        ),
        encoding="utf-8",
    )
    shim.chmod(0o755)


def _fake_tool_install_dir(fake_home: Path) -> Path:
    return fake_home / ".local" / "share" / "uv" / "tools" / "mobe"


def _shim_argv(fake_home: Path) -> list[str]:
    log = fake_home / "uv-shim-argv.log"
    if not log.exists():
        return []
    return [
        line
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _front_fake_uv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Fake HOME + PATH-fronted fake uv; returns the fake HOME."""

    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    shim_dir = tmp_path / "shim-bin"
    shim_dir.mkdir()
    _install_fake_uv(shim_dir, fake_home)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setenv("PATH", str(shim_dir) + os.pathsep + os.environ["PATH"])
    return fake_home


def _no_daemon(*_args: Any, **_kwargs: Any) -> Any:
    raise ipc_errors.DaemonUnavailableError("no daemon in guard tests")



def _write_settings(home: Path, record: dict[str, Any]) -> None:
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    (home / "settings.json").write_text(
        json.dumps(record) + "\n", encoding="utf-8"
    )


def _run_scheduler_until_skip(
    scheduler: InProcessAutoUpdateScheduler,
) -> None:
    scheduler.start()
    try:
        assert scheduler.trigger("manual-test") is True
        deadline = time.monotonic() + 10.0
        while scheduler.status()["lastSkipReason"] is None:
            assert time.monotonic() < deadline, "skip was never recorded"
            time.sleep(0.01)
        while scheduler.status()["active"]:
            assert time.monotonic() < deadline
            time.sleep(0.01)
    finally:
        scheduler.stop()


@pytest.mark.parametrize(
    ("kind", "settings"),
    [
        pytest.param(updates.INSTALL_KIND_INDEX, None, id="developer-index-unset"),
        pytest.param(updates.INSTALL_KIND_LOCAL, {"autoUpgrade": True}, id="developer-local-true"),
        pytest.param(updates.INSTALL_KIND_SCRIPT, {"autoUpgrade": False}, id="script-false"),
    ],
)
@pytest.mark.parametrize("home_kind", ["isolated", "default"])
def test_disabled_scheduler_skips_without_touching_global_tool_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    home_kind: str,
    kind: str,
    settings: dict[str, Any] | None,
) -> None:
    """Off is off in an isolated home and in the default home alike: a
    developer install whatever settings.json says, a script install that
    explicitly opted out."""

    fake_home = _front_fake_uv(monkeypatch, tmp_path)
    if home_kind == "default":
        home = fake_home / ".mobe"
        monkeypatch.delenv("MOBE_HOME", raising=False)
    else:
        home = tmp_path / "isolated-home"
        monkeypatch.setenv("MOBE_HOME", str(home))
    home.mkdir(mode=0o700)
    if settings is not None:
        _write_settings(home, settings)
    _as_install_kind(monkeypatch, kind)
    state = tmp_path / "state"
    monkeypatch.delenv("UV_TOOL_DIR", raising=False)

    events: list[tuple[str, str, dict[str, Any]]] = []
    scheduler = InProcessAutoUpdateScheduler(
        state_dir=state,
        mobe_home=home,
        logger=lambda level, event, **fields: events.append(
            (level, event, dict(fields))
        ),
    )
    _run_scheduler_until_skip(scheduler)

    status = scheduler.status()
    assert status["autoUpgradeEnabled"] is False
    assert status["lastSkipReason"] == "disabled"
    assert status["lastExitCode"] is None
    assert ("warning", "autoupdate.run.skipped", {"trigger": "manual-test", "reason": "disabled"}) in events
    assert all(event != "autoupdate.run.started" for _level, event, _f in events)
    assert not (state / LOG_FILENAME).exists()
    assert _shim_argv(fake_home) == []
    assert not _fake_tool_install_dir(fake_home).exists()


@pytest.mark.parametrize(
    "settings",
    [pytest.param(None, id="unset-defaults-on"), pytest.param({"autoUpgrade": True}, id="explicit-true")],
)
def test_enabled_scheduler_runs_the_child(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, settings: dict[str, Any] | None
) -> None:
    """Positive control for guard 1: a script install with no explicit
    opt-out lets the scheduler spawn its child."""

    fake_home = _front_fake_uv(monkeypatch, tmp_path)
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    if settings is not None:
        _write_settings(home, settings)
    monkeypatch.setenv("MOBE_HOME", str(home))
    monkeypatch.delenv("UV_TOOL_DIR", raising=False)
    _as_install_kind(monkeypatch, updates.INSTALL_KIND_SCRIPT)

    called = threading.Event()

    def runner(
        command: list[str], **_kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        called.set()
        return subprocess.CompletedProcess(command, 0, "{}\n", "")

    scheduler = InProcessAutoUpdateScheduler(
        state_dir=tmp_path / "state",
        mobe_home=home,
        runner=runner,
    )
    scheduler.start()
    try:
        assert scheduler.trigger("manual-test") is True
        assert called.wait(5.0), "enabled scheduler skipped its run"
        deadline = time.monotonic() + 5.0
        while scheduler.status()["active"]:
            assert time.monotonic() < deadline
            time.sleep(0.01)
    finally:
        scheduler.stop()

    status = scheduler.status()
    assert status["autoUpgradeEnabled"] is True
    assert status["lastSkipReason"] is None
    assert status["lastExitCode"] == 0
    assert _shim_argv(fake_home) == []


def test_daemon_application_wires_home_into_scheduler(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The daemon composition root is the one constructor that must not
    forget the home: the scheduler reads the autoUpgrade switch from THAT
    home's settings.json."""

    _as_install_kind(monkeypatch, updates.INSTALL_KIND_SCRIPT)
    state = tmp_path / "state"
    state.mkdir()
    home = tmp_path / "home"
    _write_settings(home, {"autoUpgrade": True})
    app = DaemonApplication(
        state_dir=state,
        socket_path=state / "daemon.sock",
        node_id="au-iso-wiring",
        mobe_home=home,
    **_deep_module_daemon_dependencies())
    try:
        assert app._autoupdate._mobe_home == home
        assert app._autoupdate._auto_upgrade_enabled() is True
        updates.write_auto_upgrade(False, home)
        assert app._autoupdate._auto_upgrade_enabled() is False
    finally:
        app._close()


def _child_entry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path, Path]:
    fake_home = _front_fake_uv(monkeypatch, tmp_path)
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    state = tmp_path / "state"
    monkeypatch.setenv("MOBE_HOME", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(state))
    monkeypatch.setenv("MOBE_AUTOUPDATE_IN_PROCESS_CHILD", "1")
    monkeypatch.setenv("UV_TOOL_DIR", str(Path(sys.prefix).resolve().parent))
    monkeypatch.setattr(_cli_get_services(), "_lark_auth_timer_check", lambda: None)
    return fake_home, home, state


def test_autoupdate_run_entry_skips_when_disabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """The daemon-owned child enforces an explicit opt-out itself.

    Everything below the guard is shaped POSITIVE (a script install whose
    track offers a newer wheel, prefix inside the tool dir uv would write):
    with the guard removed this run would reach the fake uv's install.
    """

    fake_home, home, state = _child_entry(monkeypatch, tmp_path)
    _write_settings(home, {"autoUpgrade": False})
    channel = fake_script_channel(monkeypatch)

    _cli_owner_1.autoupdate_run(json_output=True)

    record = json.loads(
        (state / "autoupdate-last.json").read_text(encoding="utf-8")
    )
    assert record["ok"] is True
    assert record["skipped"] is True
    assert record["skipReason"] == "disabled"
    emitted = json.loads(capsys.readouterr().out)
    assert emitted == record
    assert channel.downloads == []
    assert _shim_argv(fake_home) == []
    assert not _fake_tool_install_dir(fake_home).exists()


def test_autoupdate_run_entry_skips_a_developer_install(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """A developer install is never upgraded by the timer, even when the home
    explicitly opts in; the run records why instead of failing."""

    fake_home, home, state = _child_entry(monkeypatch, tmp_path)
    _write_settings(home, {"autoUpgrade": True})
    channel = fake_script_channel(monkeypatch)
    monkeypatch.setattr(
        updates, "current_install_kind", lambda environ=None: updates.INSTALL_KIND_VCS
    )

    _cli_owner_1.autoupdate_run(json_output=True)

    record = json.loads((state / "autoupdate-last.json").read_text(encoding="utf-8"))
    assert record["ok"] is True and record["skipped"] is True
    assert record["installKind"] == updates.INSTALL_KIND_VCS
    assert record["skipReason"] == updates.DEVELOPER_UPGRADE_HINTS[updates.INSTALL_KIND_VCS]
    assert json.loads(capsys.readouterr().out) == record
    assert channel.downloads == []
    assert _shim_argv(fake_home) == []


def test_upgrade_from_a_script_install_reaches_the_tool_dir_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Negative control for guard 2: a script install is not skipped; it
    proceeds to guard 3, which probes uv once and refuses here."""

    fake_home = _front_fake_uv(monkeypatch, tmp_path)
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("MOBE_HOME", str(home))
    monkeypatch.delenv("UV_TOOL_DIR", raising=False)
    channel = fake_script_channel(monkeypatch)
    monkeypatch.setattr(_cli_support, "_daemon_request", _no_daemon)

    with pytest.raises(_cli_get_services().CliError) as caught:
        _cli_get_services()._perform_upgrade(force=True)
    assert caught.value.code == "UPGRADE_TOOL_DIR_MISMATCH"
    assert caught.value.data["toolDirSource"] == "uv-tool-dir"
    assert _shim_argv(fake_home) == ["tool dir"]
    assert channel.downloads == []


def test_upgrade_refuses_when_prefix_outside_uv_tool_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Guards 1/2 conditions deliberately NOT hit (default home, script
    install): the backstop must still refuse, before any download."""

    fake_home = _front_fake_uv(monkeypatch, tmp_path)
    default_home = fake_home / ".mobe"
    default_home.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("MOBE_HOME", raising=False)
    monkeypatch.delenv("UV_TOOL_DIR", raising=False)
    channel = fake_script_channel(monkeypatch, before="0.4.0.dev1", after="0.4.0.dev2")
    monkeypatch.setattr(_cli_support, "_daemon_request", _no_daemon)

    with pytest.raises(_cli_get_services().CliError) as caught:
        _cli_get_services()._perform_upgrade(force=True)

    assert caught.value.code == "UPGRADE_TOOL_DIR_MISMATCH"
    data = caught.value.data
    assert data["toolDir"] == str(fake_home / ".local" / "share" / "uv" / "tools")
    assert data["toolDirSource"] == "uv-tool-dir"
    assert data["sysPrefix"] == str(Path(sys.prefix).resolve())
    assert data["installKind"] == updates.INSTALL_KIND_SCRIPT
    assert data["resolvedVersion"] == "0.4.0.dev2"
    assert data["resolvedWheel"] == wheel_name("0.4.0.dev2")
    assert "refusing to run uv tool install" in str(caught.value)
    assert _shim_argv(fake_home) == ["tool dir"]
    assert channel.downloads == []
    assert channel.receipts_written == []
    assert not _fake_tool_install_dir(fake_home).exists()


def test_upgrade_proceeds_from_default_home_script_install_and_tool_dir_prefix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Use the guarded uv tool root, not the parent of a nested runtime prefix."""

    fake_home = _front_fake_uv(monkeypatch, tmp_path)
    default_home = fake_home / ".mobe"
    default_home.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("MOBE_HOME", raising=False)
    tool_dir = _fake_tool_install_dir(fake_home).parent
    fake_uv_tool_install(monkeypatch, tool_dir)
    monkeypatch.setattr(sys, "prefix", str(tool_dir / "nested" / "runtime"))
    channel = fake_script_channel(monkeypatch, before="0.4.0.dev1", after="0.4.0.dev2")
    monkeypatch.setattr(_cli_support, "_daemon_request", _no_daemon)

    result = _cli_get_services()._perform_upgrade(force=False)

    assert result["upgraded"] is True
    assert result["resolvedVersion"] == "0.4.0.dev2"
    assert channel.downloads == [wheel_name("0.4.0.dev2")]
    argv = _shim_argv(fake_home)
    assert len(argv) == 1
    assert argv[0].startswith(
        f"tool install --force --compile-bytecode --python {sys.executable} "
    )
    assert argv[0].endswith("/" + wheel_name("0.4.0.dev2"))
    assert [receipt["installed_version"] for receipt in channel.receipts_written] == ["0.4.0.dev2"]
    assert channel.receipts_written[0]["tool_dir"] == str(tool_dir)
    install_marker = _fake_tool_install_dir(fake_home) / "INSTALLED"
    assert install_marker.exists(), "positive control never reached uv"
    assert not (fake_home / ".local" / "share" / "uv" / "tools" / "unrelated").exists()


# --------------------------------------------------------------------------
# Resolution unit tests (pure; no subprocess unless injected).
# --------------------------------------------------------------------------


def _dead_runner(*_args: Any, **_kwargs: Any) -> Any:
    raise OSError("no uv on PATH")


def _answered(stdout: str) -> Any:
    def runner(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 0, stdout, "")

    return runner


def test_resolve_uv_tool_dir_env_precedence() -> None:
    explicit = updates.resolve_uv_tool_dir(
        {"UV_TOOL_DIR": "/tmp/au-iso-explicit"}, runner=_dead_runner
    )
    assert explicit == {"toolDir": "/tmp/au-iso-explicit", "toolDirSource": "UV_TOOL_DIR"}

    probed = updates.resolve_uv_tool_dir({}, runner=_answered("/tmp/au-iso-probed\n"))
    assert probed == {"toolDir": "/tmp/au-iso-probed", "toolDirSource": "uv-tool-dir"}

    garbage = updates.resolve_uv_tool_dir(
        {"HOME": "/tmp/au-iso-fh"}, runner=_answered("installed\n")
    )
    assert garbage == {
        "toolDir": "/tmp/au-iso-fh/.local/share/uv/tools",
        "toolDirSource": "convention",
    }

    relative = updates.resolve_uv_tool_dir(
        {"HOME": "/tmp/au-iso-fh"}, runner=_answered("rel/probe\n")
    )
    assert relative["toolDirSource"] == "convention"

    xdg = updates.resolve_uv_tool_dir(
        {"XDG_DATA_HOME": "/tmp/au-iso-xdg"}, runner=_dead_runner
    )
    assert xdg == {"toolDir": "/tmp/au-iso-xdg/uv/tools", "toolDirSource": "convention"}

    failed = updates.resolve_uv_tool_dir(
        {}, runner=_answered("")
    )
    assert failed == {"toolDir": None, "toolDirSource": "unresolved"}

    unavailable = updates.resolve_uv_tool_dir({}, runner=_dead_runner)
    assert unavailable == {"toolDir": None, "toolDirSource": "unresolved"}


def test_uv_tool_dir_guard_prefix_semantics() -> None:
    prefix_parent = str(Path(sys.prefix).resolve().parent)
    inside = updates.uv_tool_dir_guard(
        {"UV_TOOL_DIR": prefix_parent}, runner=_dead_runner
    )
    assert inside["allowed"] is True
    assert inside["sysPrefix"] == str(Path(sys.prefix).resolve())

    outside = updates.uv_tool_dir_guard(
        {"UV_TOOL_DIR": "/tmp/au-iso-elsewhere"}, runner=_dead_runner
    )
    assert outside["allowed"] is False
    assert outside["toolDir"] == "/tmp/au-iso-elsewhere"

    unresolved = updates.uv_tool_dir_guard({}, runner=_dead_runner)
    assert unresolved["allowed"] is False
    assert unresolved["toolDirSource"] == "unresolved"


def test_prefix_within_normalises_symlinked_spellings(tmp_path: Path) -> None:
    # The mechanism under test: symlinked spellings of the same directory
    # must compare equal.  The production case is macOS /tmp -> /private/tmp,
    # but the test builds its OWN link so it holds on every platform (Linux
    # CI has no such alias, and hardcoding /tmp would silently stop testing
    # anything there).
    real_root = tmp_path / "real-root"
    (real_root / "env").mkdir(parents=True)
    link = tmp_path / "link-root"
    os.symlink(real_root, link)
    assert updates.installation._prefix_within(str(link / "env"), real_root)
    assert updates.installation._prefix_within(str(real_root / "env"), link)
    assert updates.installation._prefix_within(str(real_root), real_root)
    assert not updates.installation._prefix_within(str(tmp_path / "real-root-other"), real_root)




def test_auto_upgrade_defaults_on_for_script_installs_and_fails_closed(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    script = updates.INSTALL_KIND_SCRIPT

    assert updates.explicit_auto_upgrade(home) is None
    assert updates.auto_upgrade_enabled(home, install_kind=script) is True
    _write_settings(home, {"owner": "someone"})
    assert updates.auto_upgrade_enabled(home, install_kind=script) is True

    _write_settings(home, {"autoUpgrade": False})
    assert updates.auto_upgrade_enabled(home, install_kind=script) is False
    _write_settings(home, {"autoUpgrade": "true"})
    assert updates.auto_upgrade_enabled(home, install_kind=script) is False
    _write_settings(home, {"autoUpgrade": 1})
    assert updates.auto_upgrade_enabled(home, install_kind=script) is False
    _write_settings(home, {"autoUpgrade": True})
    assert updates.auto_upgrade_enabled(home, install_kind=script) is True

    (home / "settings.json").write_text("{not json", encoding="utf-8")
    assert updates.auto_upgrade_enabled(home, install_kind=script) is False
    (home / "settings.json").write_text("[true]", encoding="utf-8")
    assert updates.auto_upgrade_enabled(home, install_kind=script) is False


@pytest.mark.parametrize(
    "kind",
    [updates.INSTALL_KIND_INDEX, updates.INSTALL_KIND_VCS, updates.INSTALL_KIND_LOCAL],
)
@pytest.mark.parametrize("settings", [None, {"autoUpgrade": True}])
def test_auto_upgrade_is_off_for_developer_installs(
    tmp_path: Path, kind: str, settings: dict[str, Any] | None
) -> None:
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    if settings is not None:
        _write_settings(home, settings)
    assert updates.auto_upgrade_enabled(home, install_kind=kind) is False


def test_write_auto_upgrade_roundtrip_preserves_unrelated_keys(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    _write_settings(home, {"owner": "someone", "forwarding": "off"})
    script = updates.INSTALL_KIND_SCRIPT

    path = updates.write_auto_upgrade(False, home)
    assert path == home / "settings.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record == {
        "owner": "someone",
        "forwarding": "off",
        "autoUpgrade": False,
    }
    assert updates.auto_upgrade_enabled(home, install_kind=script) is False

    updates.write_auto_upgrade(True, home)
    assert updates.auto_upgrade_enabled(home, install_kind=script) is True
    assert json.loads(path.read_text(encoding="utf-8"))["owner"] == "someone"


def test_write_auto_upgrade_refuses_malformed_settings(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    settings = home / "settings.json"
    settings.write_text("{not json", encoding="utf-8")

    with pytest.raises(ValueError, match="cannot parse"):
        updates.write_auto_upgrade(True, home)
    assert settings.read_text(encoding="utf-8") == "{not json"


def test_config_set_cli_roundtrip_and_status_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from typer.testing import CliRunner

    home = tmp_path / "home"
    _write_settings(home, {"owner": "someone"})
    monkeypatch.setenv("MOBE_HOME", str(home))
    runner = CliRunner()
    script = updates.INSTALL_KIND_SCRIPT
    calls = []
    _script_settings(monkeypatch, tmp_path)

    def request(method, params):
        calls.append((method, params))
        return updates.UpdateSettings(home).configure(params)

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    assert updates.auto_upgrade_enabled(home, install_kind=script) is True
    result = runner.invoke(
        _cli_root_app, ["config", "set", "autoUpgrade", "false", "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["ok"] is True
    assert payload["key"] == "autoUpgrade"
    assert payload["value"] is False
    assert updates.auto_upgrade_enabled(home, install_kind=script) is False

    result = runner.invoke(
        _cli_root_app, ["config", "set", "auto-upgrade", "true", "--json"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["value"] is True
    assert updates.explicit_auto_upgrade(home) is True
    result = runner.invoke(_cli_root_app, ["config", "set", "updateTrack", "stable", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["value"] == "stable"
    assert calls == [
        ("autoupdate.configure", {"enabled": False}),
        ("autoupdate.configure", {"enabled": True}),
        ("autoupdate.configure", {"track": "stable"}),
    ]


def _script_settings(monkeypatch, tmp_path):
    from tests.support.upgrade_channel import script_installation

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(updates, "read_installation", lambda: script_installation("2.0"))
    updates.write_install_receipt(
        track="nightly", wheel_asset_name=wheel_name("2.0"), installed_version="2.0", wheel_sha256="b" * 64,
    )


def test_config_track_before_init_uses_the_installation_only(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    home = tmp_path / "absent"
    monkeypatch.setenv("MOBE_HOME", str(home))
    _script_settings(monkeypatch, tmp_path)
    monkeypatch.setattr(_cli_support, "_daemon_request", _dead_runner)
    result = CliRunner().invoke(_cli_root_app, ["config", "set", "updateTrack", "internal", "--json"])
    assert result.exit_code == 0, result.output
    assert updates.read_install_receipt().track == "internal" and not home.exists()


def test_config_set_cli_rejects_unknown_key_and_bad_value(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from typer.testing import CliRunner

    home = tmp_path / "home"
    _write_settings(home, {"owner": "someone"})
    monkeypatch.setenv("MOBE_HOME", str(home))
    runner = CliRunner()

    result = runner.invoke(_cli_root_app, ["config", "set", "nope", "true", "--json"])
    assert result.exit_code == 1
    assert json.loads(result.output)["code"] == "INVALID_CONFIGURATION"

    result = runner.invoke(
        _cli_root_app, ["config", "set", "autoUpgrade", "maybe", "--json"]
    )
    assert result.exit_code == 1
    assert json.loads(result.output)["code"] == "INVALID_CONFIGURATION"
    assert updates.explicit_auto_upgrade(home) is None
