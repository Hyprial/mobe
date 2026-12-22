"""CLI-level upgrade and timer behaviour on a script install's wheel channel."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer
from typer.testing import CliRunner

from mobe.kernel import ipc_errors

import mobe.core.app.updates as updates
from mobe.cli.commands.common import pending_restart, support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.common.services import get_services as _cli_get_services
import mobe.cli.commands.upgrade.autoupdate as _cli_owner_1
import subprocess as _cli_subprocess
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)
from tests.support.upgrade_channel import (
    FakeChannel,
    channel_wheel,
    fake_script_channel,
    fake_uv_tool_install,
    script_receipt,
)


@pytest.fixture
def tool_interpreter(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    return fake_uv_tool_install(monkeypatch, tmp_path / "tools")


@pytest.fixture(autouse=True)
def channel(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tool_interpreter: Path) -> FakeChannel:
    """An initialized isolated home on a script install offered 0.4.0.dev2."""

    (tmp_path / "home").mkdir(mode=0o700)
    monkeypatch.setenv("MOBE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for name in ("HARNESS_SOCKET_PATH", "MOBE_SOCKET_PATH", "HARNESS_CONFIG", updates.CHANNEL_BASE_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(_cli_get_services(), "_running_daemon_before_upgrade", lambda _version: None)
    monkeypatch.setattr(_cli_get_services(), "_prime_post_install_restart_imports", lambda: None)
    return fake_script_channel(monkeypatch, before="0.4.0.dev1", after="0.4.0.dev2")


def _resolved() -> dict[str, object]:
    offered = channel_wheel("0.4.0.dev2")
    return {
        "installKind": "script",
        "track": "nightly",
        "source": "https://dl.hyprial.com/wheel/nightly",
        "installedVersion": "0.4.0.dev1",
        "resolvedVersion": "0.4.0.dev2",
        "resolvedWheel": offered.name,
        "resolvedSha256": offered.sha256,
    }


def _set_auto_upgrade(home: Path, value: bool) -> None:
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    (home / "settings.json").write_text(
        json.dumps({"autoUpgrade": value}) + "\n", encoding="utf-8"
    )


def _as_timer_child(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MOBE_AUTOUPDATE_IN_PROCESS_CHILD", "1")
    monkeypatch.setattr(_cli_get_services(), "_lark_auth_timer_check", lambda: None)


def _last_run(tmp_path: Path) -> dict[str, object]:
    return json.loads((tmp_path / "state" / "autoupdate-last.json").read_text(encoding="utf-8"))


def test_post_install_import_failure_reports_daemon_recovery(monkeypatch, tmp_path):
    """A restart import failure after install reports daemon recovery."""
    from mobe.cli.commands.upgrade import commands

    monkeypatch.setattr(_cli_get_services(), "_running_daemon_before_upgrade", lambda _: {"pid": 123, "epoch": "old", "version": "0.4.0.dev1"})
    monkeypatch.setattr(
        commands,
        "_install_channel_wheel",
        lambda **kw: (subprocess.CompletedProcess([], 0, "installed", ""), updates.Installation(version="0.4.0.dev2", url=None)),
    )

    def broken_restart(*args, **kwargs):
        raise ModuleNotFoundError("No module named 'mobe.core.app.identity.impl.identity_transaction'")

    monkeypatch.setattr(commands, "_restart_daemon_onto_install", broken_restart)
    with pytest.raises(_cli_get_services().CliError) as caught:
        _cli_get_services()._perform_upgrade(force=False)
    assert caught.value.code == "UPGRADE_RESTART_FAILED"
    assert "mobe daemon restart" in str(caught.value)
    assert caught.value.data["upgradeCompleted"] is True
    assert caught.value.data["restartRequired"] is True
    assert caught.value.data["resolvedVersion"] == "0.4.0.dev2"


def test_post_install_path_is_primed_before_install(monkeypatch, tmp_path):
    """No old/new module mixture is deferred to the recovery catch path."""
    from mobe.cli.commands.upgrade import commands

    monkeypatch.setattr(_cli_get_services(), "_running_daemon_before_upgrade", lambda _: {"pid": 123, "epoch": "old", "version": "0.4.0.dev1"})
    events: list[str] = []
    monkeypatch.setattr(_cli_get_services(), "_prime_post_install_restart_imports", lambda: events.append("prime"))

    def install(**_kwargs):
        assert events == ["prime"]
        events.append("install")
        return subprocess.CompletedProcess([], 0, "installed", ""), updates.Installation(version="0.4.0.dev2", url=None)

    monkeypatch.setattr(commands, "_install_channel_wheel", install)
    monkeypatch.setattr(
        commands,
        "_restart_daemon_onto_install",
        lambda result, **_kwargs: {**result, "restartRequired": False},
    )

    result = _cli_get_services()._perform_upgrade(force=False)

    assert result["upgraded"] is True
    assert events == ["prime", "install"]


def test_usage_advertises_upgrade_commands() -> None:
    """Pins the top-level help inventory that gates the blackbox upgrade check."""

    result = CliRunner().invoke(_cli_root_app, ["help", "--json"])
    assert result.exit_code == 0
    assert "  mobe daemon" in json.loads(result.stdout)["usage"].splitlines()
    assert "  mobe daemon upgrade" not in json.loads(result.stdout)["usage"]


@pytest.mark.parametrize("tool_dir", ["absolute", "relative", "with-parent"])
def test_perform_upgrade_installs_the_verified_wheel_with_this_interpreter(
    monkeypatch: pytest.MonkeyPatch, channel: FakeChannel, tmp_path: Path, tool_dir: str
) -> None:
    """Keep this process's interpreter and record the tool directory as a clean absolute path."""

    if tool_dir == "relative":
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("UV_TOOL_DIR", "tools")
    elif tool_dir == "with-parent":
        monkeypatch.setenv("UV_TOOL_DIR", str(tmp_path / "home" / ".." / "tools"))
    monkeypatch.setenv("UV_PYTHON", "3.99")
    calls: dict[str, object] = {}

    def fake_run(args, **kwargs):  # type: ignore[no-untyped-def]
        calls["args"] = args
        calls["kwargs"] = kwargs
        return subprocess.CompletedProcess(args, 0, "installed\n", "")

    monkeypatch.setattr(_cli_subprocess, "run", fake_run)

    result = _cli_get_services()._perform_upgrade(force=False)

    offered = channel_wheel("0.4.0.dev2")
    assert result["upgraded"] is True and result["restartRequired"] is False
    assert result["restart"]["reason"] == "daemon was not running; restart skipped"
    assert {key: result[key] for key in _resolved()} == _resolved()
    install_argv = calls["args"]
    assert install_argv[:7] == [
        "uv", "tool", "install", "--force", "--compile-bytecode", "--python", sys.executable,
    ]
    assert len(install_argv) == 8
    assert Path(install_argv[7]).name == offered.name
    child = calls["kwargs"]["env"]
    stage = Path(child["UV_TOOL_DIR"])
    assert stage.parent == tmp_path / "tools"
    assert not stage.exists()
    assert child == {
        **updates.uv_install_environment(),
        "UV_TOOL_DIR": str(stage),
        "UV_TOOL_BIN_DIR": str(stage / "entrypoints"),
    }
    assert calls["kwargs"]["env"]["UV_PYTHON"] == "3.99"
    assert channel.downloads == [offered.name]
    assert channel.receipts_written == [
        {
            "track": "nightly",
            "wheel_asset_name": offered.name,
            "wheel_sha256": offered.sha256,
            "installed_version": "0.4.0.dev2",
            "tool_dir": str(tmp_path / "tools"),
        }
    ]


@pytest.mark.parametrize("interpreter_state", ["missing", "directory", "non-executable"])
def test_perform_upgrade_preserves_receipt_when_installed_interpreter_is_unusable(
    monkeypatch: pytest.MonkeyPatch,
    channel: FakeChannel,
    tool_interpreter: Path,
    interpreter_state: str,
) -> None:
    if interpreter_state == "non-executable":
        posix_interpreter = tool_interpreter.parents[1] / "bin" / "python"
        posix_interpreter.parent.mkdir(exist_ok=True)
        posix_interpreter.touch()
        tool_interpreter = posix_interpreter

        def deny_execute(path: Path, mode: int) -> bool:
            assert (path, mode) == (posix_interpreter, 1)
            return False

        monkeypatch.setattr(pending_restart, "file_modes_are_significant", lambda: True)
        monkeypatch.setattr(pending_restart, "os", SimpleNamespace(access=deny_execute, X_OK=1))

    def fake_run(argv, **_kwargs):
        if interpreter_state != "non-executable":
            tool_interpreter.unlink()
            if interpreter_state == "directory":
                tool_interpreter.mkdir()
        return subprocess.CompletedProcess(argv, 0, "installed\n", "")

    monkeypatch.setattr(_cli_subprocess, "run", fake_run)

    with pytest.raises(_cli_get_services().CliError) as caught:
        _cli_get_services()._perform_upgrade(force=False)

    assert caught.value.code == "UPGRADE_REPORT_FAILED"
    assert str(tool_interpreter) in str(caught.value)
    assert channel.downloads == [channel_wheel("0.4.0.dev2").name]
    assert channel.receipts_written == []


def test_perform_upgrade_reports_rejected_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        _cli_subprocess, "run", lambda argv, **_: subprocess.CompletedProcess(argv, 0, "", "")
    )

    def reject_receipt(**_kwargs):
        raise ValueError("invalid wheel data")

    monkeypatch.setattr(updates, "write_install_receipt", reject_receipt)

    with pytest.raises(_cli_get_services().CliError, match="invalid wheel data") as caught:
        _cli_get_services()._perform_upgrade(force=False)

    assert caught.value.code == "UPGRADE_REPORT_FAILED"


def test_perform_upgrade_noop_skips_uv_install(
    monkeypatch: pytest.MonkeyPatch, channel: FakeChannel
) -> None:
    installed = script_receipt("0.4.0.dev1")
    monkeypatch.setattr(
        updates,
        "resolve_channel_wheel",
        lambda track, **_: updates.ChannelWheel(
            track=track, url="https://dl.example.test/x", name=installed.wheel_asset_name,
            sha256=installed.wheel_sha256, version="0.4.0.dev1",
        ),
    )
    invoked: list[tuple] = []
    monkeypatch.setattr(
        _cli_subprocess,
        "run",
        lambda *a, **k: invoked.append((a, k))
        or subprocess.CompletedProcess(a[0], 0, "", ""),
    )

    result = _cli_get_services()._perform_upgrade(force=False)

    assert result["upgraded"] is False
    assert result["reason"] == "already at the track's wheel"
    assert result["resolvedVersion"] == "0.4.0.dev1"
    assert result["resolvedSha256"] == installed.wheel_sha256
    assert invoked == []
    assert channel.downloads == []
    assert channel.receipts_written == []


def test_a_developer_install_is_skipped_with_a_hint_not_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        updates,
        "read_installation",
        lambda dist_name="mobe": updates.Installation(version="0.4.0.dev1", url=None, from_package_index=True),
    )
    monkeypatch.setattr(
        updates,
        "resolve_channel_wheel",
        lambda *_a, **_k: pytest.fail("a developer install must not read the channel"),
    )

    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["skipped"] is True
    assert payload["upgraded"] is False
    assert payload["installKind"] == updates.INSTALL_KIND_INDEX
    assert payload["skipReason"] == updates.DEVELOPER_UPGRADE_HINTS[updates.INSTALL_KIND_INDEX]


def test_autoupdate_run_records_success(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    _as_timer_child(monkeypatch)
    upgrade_kwargs: dict[str, object] = {}

    def perform(force: bool, **kwargs: object) -> dict[str, object]:
        upgrade_kwargs.update(kwargs)
        return {
            "ok": True,
            "upgraded": False,
            "track": "nightly",
            "resolvedVersion": "0.4.0.dev1",
            "resolvedSha256": "a" * 64,
            "restartRequired": False,
        }

    monkeypatch.setattr(_cli_get_services(), "_perform_upgrade", perform)

    _cli_owner_1.autoupdate_run(json_output=True)

    record = _last_run(tmp_path)
    assert record["ok"] is True and record["upgraded"] is False
    assert "upgradeSteps" in record
    assert record["track"] == "nightly"
    assert record["resolvedVersion"] == "0.4.0.dev1"
    assert record["resolvedSha256"] == "a" * 64
    assert record["restartRequired"] is False
    assert record["autoRestart"] == {"scheduled": False, "reason": "no pending restart"}
    assert isinstance(record["at"], str) and record["at"]
    emitted = json.loads(capsys.readouterr().out)
    assert emitted == record
    assert upgrade_kwargs == {"restart": False, "awaiting_confirmation": True}


def test_explicit_upgrade_does_not_apply_the_idle_agent_gate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mobe.cli.commands.upgrade import commands

    before = {"pid": 4101, "epoch": "old", "version": "0.4.0.dev1"}
    monkeypatch.setattr(_cli_get_services(), "_running_daemon_before_upgrade", lambda _version: before)
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        commands,
        "_install_channel_wheel",
        lambda **_kwargs: (
            subprocess.CompletedProcess([], 0, "installed", ""),
            updates.Installation(url=None, version="0.4.0.dev2"),
        ),
    )
    monkeypatch.setattr(
        commands,
        "_restart_daemon_onto_install",
        lambda result, **kwargs: calls.append(kwargs) or {
            **result,
            "restartRequired": False,
            "restart": {"attempted": True, "restarted": True},
        },
    )
    result = _cli_get_services()._perform_upgrade(force=False)

    assert result["restart"]["restarted"] is True
    assert calls and calls[0]["before"] == before


def test_autoupdate_run_restarts_onto_the_install_when_idle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Owner 2026-12-10: after a scheduled install the daemon restarts by itself."""

    _as_timer_child(monkeypatch)
    order: list[str] = []
    monkeypatch.setattr(
        _cli_get_services(),
        "_perform_upgrade",
        lambda force, **_kwargs: order.append("install") or {
            "ok": True, "upgraded": True, "restartRequired": True,
            "restart": {"attempted": False, "awaitingConfirmation": True},
        },
    )

    monkeypatch.setattr(updates, "spawn_pending_restart", lambda state: 4321)

    def when_idle(spawn_apply) -> dict[str, object]:
        assert spawn_apply() == 4321
        order.append("restart")
        assert _last_run(tmp_path)["upgraded"] is False
        assert _last_run(tmp_path)["wheelInstalled"] is True
        return {"scheduled": True, "pid": 4321, "via": "mobe daemon upgrade apply"}

    monkeypatch.setattr(_cli_owner_1, "apply_pending_restart_when_idle", when_idle)

    _cli_owner_1.autoupdate_run(json_output=True)

    assert order == ["install", "restart"]
    assert _last_run(tmp_path)["autoRestart"] == {
        "scheduled": True, "pid": 4321, "via": "mobe daemon upgrade apply"
    }


def test_autoupdate_child_upgrades_a_script_install_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No ``autoUpgrade`` in settings.json: a script install upgrades on schedule."""

    _as_timer_child(monkeypatch)
    calls: list[bool] = []
    monkeypatch.setattr(
        _cli_get_services(),
        "_perform_upgrade",
        lambda force, **_kwargs: calls.append(force) or {"ok": True, "upgraded": False},
    )

    _cli_owner_1.autoupdate_run(json_output=True)

    assert calls == [False]
    assert _last_run(tmp_path)["ok"] is True


def test_autoupdate_child_honours_an_explicit_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _as_timer_child(monkeypatch)
    _set_auto_upgrade(tmp_path / "home", False)
    monkeypatch.setattr(
        _cli_get_services(),
        "_perform_upgrade",
        lambda *_a, **_k: pytest.fail("autoUpgrade false must skip the scheduled run"),
    )

    _cli_owner_1.autoupdate_run(json_output=True)

    record = _last_run(tmp_path)
    assert record["skipped"] is True
    assert record["skipReason"] == updates.AUTOUPGRADE_DISABLED_REASON


@pytest.mark.parametrize(
    "kind",
    (updates.INSTALL_KIND_INDEX, updates.INSTALL_KIND_VCS, updates.INSTALL_KIND_LOCAL),
)
def test_autoupdate_child_records_a_developer_install_skip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    _as_timer_child(monkeypatch)
    _set_auto_upgrade(tmp_path / "home", True)
    monkeypatch.setattr(updates, "current_install_kind", lambda environ=None: kind)
    monkeypatch.setattr(
        _cli_get_services(),
        "_perform_upgrade",
        lambda *_a, **_k: pytest.fail("a developer install must not upgrade on schedule"),
    )

    _cli_owner_1.autoupdate_run(json_output=True)

    record = _last_run(tmp_path)
    assert record["ok"] is True
    assert record["skipped"] is True
    assert record["installKind"] == kind
    assert record["skipReason"] == updates.DEVELOPER_UPGRADE_HINTS[kind]
    assert isinstance(record["at"], str) and record["at"]


def test_manual_run_on_a_developer_install_skips_without_asking_the_daemon(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.delenv("MOBE_AUTOUPDATE_IN_PROCESS_CHILD", raising=False)
    monkeypatch.setattr(updates, "current_install_kind", lambda environ=None: updates.INSTALL_KIND_VCS)
    monkeypatch.setattr(
        _cli_support,
        "_daemon_request",
        lambda *_a, **_k: pytest.fail("a developer install must not trigger the scheduler"),
    )

    _cli_owner_1.autoupdate_run(json_output=True)

    payload = json.loads(capsys.readouterr().out)
    assert payload["skipped"] is True
    assert payload["installKind"] == updates.INSTALL_KIND_VCS
    assert not (tmp_path / "state" / "autoupdate-last.json").exists()


def test_legacy_timer_run_delegates_to_live_daemon_scheduler(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.delenv("MOBE_AUTOUPDATE_IN_PROCESS_CHILD", raising=False)
    calls: list[tuple[str, float]] = []

    def daemon_request(
        method: str,
        _params: object = None,
        *,
        timeout: float = 15.0,
        restore_wait: float | None = None,
    ) -> dict[str, object]:
        del restore_wait
        calls.append((method, timeout))
        return {"ok": True, "triggered": True, "reason": "accepted"}

    monkeypatch.setattr(_cli_support, "_daemon_request", daemon_request)
    monkeypatch.setattr(
        _cli_get_services(),
        "_perform_upgrade",
        lambda *_args, **_kwargs: pytest.fail(
            "legacy timer executed upgrade outside daemon scheduler"
        ),
    )

    _cli_owner_1.autoupdate_run(json_output=True)

    assert calls == [("autoupdate.trigger", 2.0)]
    assert json.loads(capsys.readouterr().out)["triggered"] is True
    assert not (tmp_path / "state" / "autoupdate-last.json").exists()


def test_autoupdate_run_without_daemon_does_not_upgrade(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.delenv("MOBE_AUTOUPDATE_IN_PROCESS_CHILD", raising=False)

    def unavailable(*_args: object, **_kwargs: object) -> object:
        raise ipc_errors.DaemonUnavailableError("daemon is not running", {})

    monkeypatch.setattr(_cli_support, "_daemon_request", unavailable)
    monkeypatch.setattr(
        _cli_get_services(),
        "_perform_upgrade",
        lambda *_args, **_kwargs: pytest.fail(
            "autoupdate run upgraded locally without its daemon owner"
        ),
    )

    _cli_owner_1.autoupdate_run(json_output=True)

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["skipped"] is True
    assert payload["skipReason"] == "daemon unavailable"
    assert not (tmp_path / "state" / "autoupdate-last.json").exists()


@pytest.mark.parametrize("command", ["install", "uninstall"])
def test_legacy_timer_commands_are_absent(command: str) -> None:
    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", command])

    assert result.exit_code != 0
    assert "No such command" in result.output


def test_autoupdate_child_records_a_declined_downgrade(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    _as_timer_child(monkeypatch)

    def perform(force: bool, **kwargs: object) -> dict[str, object]:
        assert force is False
        assert "allow_downgrade" not in kwargs
        return {
            "ok": True,
            "upgraded": False,
            "track": "stable",
            "resolvedVersion": "0.5.5.5",
            "declinedDowngrade": True,
            "reason": "track stable offers 0.5.5.5, older than the installed 0.5.5.6; refusing to move backwards",
            "restartRequired": False,
        }

    monkeypatch.setattr(_cli_get_services(), "_perform_upgrade", perform)

    _cli_owner_1.autoupdate_run(json_output=True)

    record = json.loads(capsys.readouterr().out)
    assert record["upgraded"] is False
    assert record["declinedDowngrade"] is True
    assert "refusing to move backwards" in record["reason"]


def test_autoupdate_run_records_failure_and_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    _as_timer_child(monkeypatch)

    def boom(force: bool, **_kwargs: object) -> dict:
        raise _cli_get_services().CliError("UPGRADE_CHECK_FAILED", "remote offline")

    monkeypatch.setattr(_cli_get_services(), "_perform_upgrade", boom)

    with pytest.raises(typer.Exit):
        _cli_owner_1.autoupdate_run(json_output=True)

    record = json.loads(
        (tmp_path / "state" / "autoupdate-last.json").read_text(encoding="utf-8")
    )
    assert record["ok"] is False
    assert record["code"] == "UPGRADE_CHECK_FAILED" and record["error"] == "remote offline"
    emitted = json.loads(capsys.readouterr().out)
    assert emitted["ok"] is False and emitted["code"] == "UPGRADE_CHECK_FAILED"


def test_autoupdate_run_records_lark_auth_watchdog_outcome(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """The watchdog hangs on the timer (#142): its outcome lands in the
    last-run record on success AND on upgrade failure, and never fails the
    run itself."""

    monkeypatch.setenv("MOBE_AUTOUPDATE_IN_PROCESS_CHILD", "1")
    monkeypatch.setattr(
        _cli_get_services(),
        "_lark_auth_timer_check",
        lambda: {"status": "awaiting_user", "notified": True},
    )
    monkeypatch.setattr(
        _cli_get_services(),
        "_perform_upgrade",
        lambda force, **_kwargs: {"ok": True, "upgraded": False},
    )

    _cli_owner_1.autoupdate_run(json_output=True)

    record = json.loads(
        (tmp_path / "state" / "autoupdate-last.json").read_text(encoding="utf-8")
    )
    assert record["larkAuth"] == {"status": "awaiting_user", "notified": True}
    emitted = json.loads(capsys.readouterr().out)
    assert emitted == record

    def boom(force: bool, **_kwargs: object) -> dict:
        raise _cli_get_services().CliError("UPGRADE_CHECK_FAILED", "remote offline")

    monkeypatch.setattr(_cli_get_services(), "_perform_upgrade", boom)
    with pytest.raises(typer.Exit):
        _cli_owner_1.autoupdate_run(json_output=True)
    record = json.loads(
        (tmp_path / "state" / "autoupdate-last.json").read_text(encoding="utf-8")
    )
    assert record["ok"] is False
    assert record["larkAuth"]["status"] == "awaiting_user"


def test_lark_auth_timer_check_degrades_and_never_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hook must be invisible on machines without lark-cli and must
    collapse any failure into the record instead of failing the timer."""

    from mobe.core.edge.adapters.platform.lark.credentials import reauth

    monkeypatch.setattr(reauth, "find_lark_cli", lambda: None)
    assert _cli_get_services()._lark_auth_timer_check() is None

    monkeypatch.setattr(reauth, "find_lark_cli", lambda: "/nonexistent/lark-cli")

    def boom(*args: object, **kwargs: object) -> object:
        raise RuntimeError("daemon down")

    monkeypatch.setattr(reauth, "check", boom)
    assert _cli_get_services()._lark_auth_timer_check() == {"status": "error", "error": "RuntimeError"}


def test_perform_upgrade_maps_uv_timeout_to_stable_cli_error(
    monkeypatch: pytest.MonkeyPatch, channel: FakeChannel
) -> None:
    def hang(args, **kwargs):  # type: ignore[no-untyped-def]
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(_cli_subprocess, "run", hang)

    with pytest.raises(_cli_get_services().CliError) as caught:
        _cli_get_services()._perform_upgrade(force=False)
    assert caught.value.code == "UPGRADE_FAILED"
    assert "timed out after 300s" in str(caught.value)
    assert caught.value.data == _resolved()
    assert f"track=nightly wheel={channel_wheel('0.4.0.dev2').name}" in str(caught.value)
    assert channel.receipts_written == []


def test_perform_upgrade_maps_an_unrunnable_uv_to_stable_cli_error(
    monkeypatch: pytest.MonkeyPatch, channel: FakeChannel
) -> None:
    def no_uv(args, **kwargs):  # type: ignore[no-untyped-def]
        raise OSError("No such file or directory: uv")

    monkeypatch.setattr(_cli_subprocess, "run", no_uv)

    with pytest.raises(_cli_get_services().CliError) as caught:
        _cli_get_services()._perform_upgrade(force=False)
    assert caught.value.code == "UPGRADE_FAILED"
    assert "cannot run uv" in str(caught.value)
    assert caught.value.data == _resolved()
    assert channel.receipts_written == []


def test_perform_upgrade_reports_a_failed_uv_install(
    monkeypatch: pytest.MonkeyPatch, channel: FakeChannel
) -> None:
    monkeypatch.setattr(
        _cli_subprocess,
        "run",
        lambda args, **_k: subprocess.CompletedProcess(args, 2, "", "error: wheel is not supported\n"),
    )

    with pytest.raises(_cli_get_services().CliError) as caught:
        _cli_get_services()._perform_upgrade(force=False)
    assert caught.value.code == "UPGRADE_FAILED"
    assert "uv tool install failed (exit 2)" in str(caught.value)
    assert "error: wheel is not supported" not in str(caught.value)
    assert channel.receipts_written == []


def test_missing_uv_refuses_before_any_download(
    monkeypatch: pytest.MonkeyPatch, channel: FakeChannel
) -> None:
    def not_found(environ=None):  # type: ignore[no-untyped-def]
        raise updates.UpdateProbeError("uv was not found on PATH or at /x/uv")

    monkeypatch.setattr(updates, "locate_uv", not_found)

    with pytest.raises(_cli_get_services().CliError) as caught:
        _cli_get_services()._perform_upgrade(force=False)
    assert caught.value.code == "UPGRADE_UV_NOT_FOUND"
    assert "uv was not found" in str(caught.value)
    assert channel.downloads == []


def test_a_digest_mismatch_installs_nothing(
    monkeypatch: pytest.MonkeyPatch, channel: FakeChannel
) -> None:
    def tampered(wheel, directory, **_kwargs):  # type: ignore[no-untyped-def]
        raise updates.UpdateProbeError(f"SHA-256 mismatch: {wheel.name} (nothing installed)")

    monkeypatch.setattr(updates, "download_wheel", tampered)
    monkeypatch.setattr(
        _cli_subprocess, "run", lambda *_a, **_k: pytest.fail("uv must not run on a bad digest")
    )

    with pytest.raises(_cli_get_services().CliError) as caught:
        _cli_get_services()._perform_upgrade(force=False)
    assert caught.value.code == "UPGRADE_CHECK_FAILED"
    assert "SHA-256 mismatch" in str(caught.value)
    assert channel.receipts_written == []


def test_an_installed_version_other_than_the_offer_is_not_restarted_onto(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    channel = fake_script_channel(
        monkeypatch, before="0.4.0.dev1", after="0.4.0.dev3", offered="0.4.0.dev2"
    )
    monkeypatch.setattr(
        _cli_subprocess, "run", lambda args, **_k: subprocess.CompletedProcess(args, 0, "", "")
    )

    with pytest.raises(_cli_get_services().CliError) as caught:
        _cli_get_services()._perform_upgrade(force=False)
    assert caught.value.code == "UPGRADE_VERSION_MISMATCH"
    assert caught.value.data["installedVersion"] == "0.4.0.dev3"
    assert channel.receipts_written == []


def test_autoupdate_run_records_unexpected_failures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    _as_timer_child(monkeypatch)

    def boom(force: bool, **_kwargs: object) -> dict:
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(_cli_get_services(), "_perform_upgrade", boom)

    with pytest.raises(typer.Exit):
        _cli_owner_1.autoupdate_run(json_output=True)

    record = json.loads(
        (tmp_path / "state" / "autoupdate-last.json").read_text(encoding="utf-8")
    )
    assert record["ok"] is False
    assert record["code"] == "UNEXPECTED" and "disk on fire" in record["error"]
