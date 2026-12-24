"""#28: ``mobe daemon upgrade status`` tells a person what is actually going on.

The old human output was the raw dict.  Its first lines were ``installed:
False, loaded: False`` -- the *legacy* launchd unit -- while the daemon's
scheduler ran the upgrades at 03:17 and 15:17.  And on macOS/Linux with the
daemon up, ``pendingRestart`` (documented in mobe-ops) was absent, while a
stale "awaiting confirmation" in ``lastRun`` outlived the restart that
applied it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

import mobe.core.app.updates as updates
from mobe.kernel import ipc_errors
from tests.support.upgrade_channel import fake_script_channel, script_installation, script_receipt
from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.common.services import get_services as _cli_get_services
from mobe.core.app.updates.pending import PENDING_RESTART_FILE
import mobe.cli.commands.upgrade.autoupdate as _cli_owner_1
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)

_RECORDED_PID = 6786
_PENDING = {
    "track": "internal",
    "version": "0.4.6",
    "wheel": "mobe-0.4.6-py3-none-any.whl",
    "sha256": "48e18b89" * 8,
    "before": {"pid": _RECORDED_PID, "epoch": "old", "version": "0.4.5"},
    "installedAt": "2026-09-26T07:17:44+00:00",
}
_LAST_RUN = {
    "ok": True,
    "at": "2026-09-26T07:17:46+00:00",
    "track": "internal",
    "resolvedVersion": "0.4.6",
    "resolvedSha256": "48e18b89" * 8,
    "upgraded": True,
    "restartRequired": True,
    "restart": {"attempted": False, "awaitingConfirmation": True},
}


def _status(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "ok": True,
        "platform": "darwin",
        "unit": None,
        "installed": False,
        "loaded": False,
        "schedule": [{"hour": 3, "minute": 17}, {"hour": 15, "minute": 17}],
        "lastRun": _LAST_RUN,
        "autoUpgradeEnabled": True,
        "installKind": "script",
        "track": "internal",
        "currentVersion": "0.4.6",
        "availableVersion": "0.4.7",
        "scheduler": {"running": True, "active": False, "nextRunAt": "2026-09-27T03:17:00"},
        "pendingRestart": None,
        "pendingRestartState": None,
        "pendingAppMigrations": [],
        "pendingAppMigrationsUnreadable": [],
        "pendingAppMigrationsScanError": None,
    }
    base.update(overrides)
    return base


def test_on_and_running_reports_only_the_daemon_scheduler() -> None:
    text = _cli_owner_1._render_autoupdate_status(_status())
    lines = text.splitlines()
    assert lines[0].endswith("automatic upgrade: on")
    assert "03:17 and 15:17" in text
    assert "running, next run 2026-09-27 03:17" in text
    assert "ok, installed 0.4.6" in text
    assert "  track        internal" in lines
    assert "  version      installed 0.4.6, track offers 0.4.7" in lines
    assert "legacy unit" not in text
    assert "False" not in text


def test_every_line_fits_80_columns_so_no_command_is_wrapped_in_half() -> None:
    """Rich hard-wraps at 80 when stdout is not a terminal; a wrapped
    ``mobe daemon upgrade apply`` cannot be copied."""
    for status in (
        _status(pendingRestart=_PENDING, pendingRestartState="waiting"),
        _status(pendingRestart=_PENDING, pendingRestartState="unverified"),
        _status(autoUpgradeEnabled=False, scheduler={"running": False}),
        _status(installed=True, loaded=True),
    ):
        for line in _cli_owner_1._render_autoupdate_status(status).splitlines():
            assert len(line) <= 80, line


@pytest.mark.parametrize(
    ("state", "expected", "command"),
    [
        ("waiting", "waiting: 0.4.6 installed; the daemon runs", "apply it now with: mobe daemon upgrade apply"),
        ("applied", "done: the running daemon already has 0.4.6", None),
        ("unverified", "could not check the daemon", "check and apply with: mobe daemon upgrade apply"),
    ],
)
def test_pending_restart_says_whether_it_is_still_owed(
    state: str, expected: str, command: str | None
) -> None:
    text = _cli_owner_1._render_autoupdate_status(
        _status(pendingRestart=_PENDING, pendingRestartState=state)
    )
    assert expected in text
    if command is None:
        assert "mobe daemon upgrade apply" not in text
    else:
        assert f"               {command}" in text.splitlines()


def test_off_names_the_command_that_turns_it_on() -> None:
    text = _cli_owner_1._render_autoupdate_status(_status(autoUpgradeEnabled=False))
    assert "automatic upgrade: off" in text
    assert "mobe config set autoUpgrade true" in text


def test_a_failed_or_skipped_run_says_why() -> None:
    failed = _cli_owner_1._render_autoupdate_status(
        _status(lastRun={"ok": False, "at": "2026-09-26T07:17:46+00:00", "code": "UPDATE_FETCH_FAILED", "error": "timed out"})
    )
    assert "failed: UPDATE_FETCH_FAILED: timed out" in failed
    skipped = _cli_owner_1._render_autoupdate_status(
        _status(lastRun={"ok": True, "at": "2026-09-26T07:17:46+00:00", "skipped": True, "skipReason": "disabled"})
    )
    assert "skipped: disabled" in skipped
    never = _cli_owner_1._render_autoupdate_status(_status(lastRun=None))
    assert "last run     never" in never


def test_waiting_restart_does_not_promise_a_service_manager() -> None:
    text = _cli_owner_1._render_autoupdate_status(
        _status(pendingRestart=_PENDING, pendingRestartState="waiting")
    )
    assert "mobe daemon restart" in text
    assert "it restarts by itself" not in text


def test_developer_install_says_automatic_upgrade_is_not_available() -> None:
    reason = updates.DEVELOPER_UPGRADE_HINTS[updates.INSTALL_KIND_INDEX]
    text = _cli_owner_1._render_autoupdate_status(
        _status(
            autoUpgradeEnabled=False,
            installKind=updates.INSTALL_KIND_INDEX,
            track=None,
            availableVersion=None,
            skipReason=reason,
        )
    )
    lines = text.splitlines()
    assert lines[0].endswith("automatic upgrade: not available")
    assert f"  install      {reason}" in lines
    assert "mobe config set autoUpgrade true" not in text
    assert "  track" not in text


def test_an_unreadable_track_says_why_the_offer_is_unknown() -> None:
    text = _cli_owner_1._render_autoupdate_status(
        _status(availableVersion=None, availableError="SHA256SUMS missing for track internal (HTTP 404)")
    )
    assert "track offers unknown (SHA256SUMS missing for track internal (HTTP 404))" in text


def test_unreachable_daemon_says_runs_need_it() -> None:
    text = _cli_owner_1._render_autoupdate_status(_status(scheduler={"running": False, "active": False}))
    assert "scheduled runs happen only while the daemon runs" in text


_OLD_DAEMON = {"pid": _RECORDED_PID, "epoch": "old", "version": "0.4.5"}
_NEW_DAEMON = {"pid": _RECORDED_PID + 1, "epoch": "new", "version": "0.4.6"}


def _platform_home(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    daemon: dict[str, object] | None,
    pending: dict[str, object] | None = None,
) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / PENDING_RESTART_FILE).write_text(
        json.dumps(_PENDING if pending is None else pending), encoding="utf-8"
    )
    monkeypatch.setattr(_cli_get_services(), "_mobe_home", lambda: tmp_path)
    monkeypatch.setattr(_cli_get_services(), "_state_dir", lambda: state)
    def request(method: str, _params: object = None, **_kwargs: object) -> object:
        if method == "autoupdate.status":
            return {"running": True, "active": False, "nextRunAt": "2026-09-27T03:17:00"}
        if method == "upgrade.steps.status":
            return {"steps": [], "pending": [], "legacyArgvFiles": [], "legacyProcesses": []}
        raise AssertionError(method)

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    def probe(timeout: float = 0.5) -> dict[str, object]:
        assert timeout <= 1.0  # status stays cheap
        if daemon is None:
            raise ipc_errors.DaemonUnavailableError("no daemon", {})
        return {"running": True, **daemon}

    monkeypatch.setattr(_cli_get_services(), "_daemon_probe", probe)
    monkeypatch.setattr("mobe.cli.commands.common.pending_restart.daemon_socket_absent", lambda _path: False)


@pytest.mark.parametrize(
    ("daemon", "state"),
    [
        (_OLD_DAEMON, "waiting"),
        (_NEW_DAEMON, "applied"),
        (None, "unverified"),
        ({**_NEW_DAEMON, "version": "0.4.5"}, "waiting"),
        ({**_OLD_DAEMON, "version": "0.4.6"}, "waiting"),
        ({"pid": _RECORDED_PID + 1}, "unverified"),
        ({"pid": _RECORDED_PID + 1, "epoch": "new"}, "unverified"),
        ({"pid": _RECORDED_PID + 1, "version": "0.4.6"}, "unverified"),
        ({**_NEW_DAEMON, "epoch": "old"}, "waiting"),
    ],
    ids=[
        "same-generation",
        "new-generation-on-target",
        "no-daemon",
        "new-pid-on-old-version",
        "same-generation-reports-target",
        "new-pid-without-version-or-epoch",
        "new-pid-without-version",
        "new-pid-without-epoch",
        "new-pid-same-epoch",
    ],
)
def test_status_reports_pending_restart_and_whether_it_is_owed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, daemon: dict[str, object] | None, state: str
) -> None:
    _platform_home(monkeypatch, tmp_path, daemon=daemon)
    fake_script_channel(monkeypatch, before="0.4.6", after="0.4.6", track="internal")
    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["pendingRestart"] == _PENDING
    assert payload["pendingRestartState"] == state
    assert payload["restartRequired"] is (state != "applied")
    assert payload["restartHint"] == (None if state == "applied" else "mobe daemon restart")
    assert payload["installed"] is False and payload["loaded"] is False


@pytest.mark.parametrize(
    ("daemon", "state"),
    [
        (_NEW_DAEMON, "applied"),
        ({**_NEW_DAEMON, "version": "0.4.5"}, "waiting"),
        ({"pid": _RECORDED_PID + 1}, "unverified"),
    ],
    ids=["new-pid-on-target", "new-pid-on-old-version", "new-pid-without-version"],
)
def test_status_judges_a_record_without_epoch_by_the_running_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, daemon: dict[str, object], state: str
) -> None:
    legacy = {**_PENDING, "before": {"pid": _RECORDED_PID, "version": "0.4.5"}}
    _platform_home(monkeypatch, tmp_path, daemon=daemon, pending=legacy)
    fake_script_channel(monkeypatch, before="0.4.6", after="0.4.6", track="internal")
    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["pendingRestartState"] == state
    assert payload["restartRequired"] is (state != "applied")


def test_status_json_reports_install_kind_track_and_the_offered_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _platform_home(monkeypatch, tmp_path, daemon=_OLD_DAEMON)
    fake_script_channel(monkeypatch, before="0.4.5", after="0.4.6", track="internal")
    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["autoUpgradeEnabled"] is True
    assert payload["installKind"] == "script"
    assert payload["track"] == "internal"
    assert payload["currentVersion"] == "0.4.5"
    assert payload["availableVersion"] == "0.4.6"
    assert payload["availableDecision"] == "upgrade"
    assert payload["availableWheel"].startswith("mobe-0.4.6-")
    assert payload["source"].endswith("/wheel/internal")
    assert "skipReason" not in payload


def test_status_json_reports_the_installed_wheel_as_current(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _platform_home(monkeypatch, tmp_path, daemon=_OLD_DAEMON)
    fake_script_channel(monkeypatch, before="0.4.6", after="0.4.6", track="internal")
    receipt = script_receipt("0.4.6", track="internal")
    monkeypatch.setattr(
        updates,
        "resolve_channel_wheel",
        lambda track, **_: updates.ChannelWheel(
            track=track, url="https://dl.example.test/x", name=receipt.wheel_asset_name,
            sha256=receipt.wheel_sha256, version="0.4.6",
        ),
    )
    payload = json.loads(
        CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status", "--json"]).output
    )
    assert payload["availableDecision"] == "current"


def test_status_json_keeps_the_rest_when_the_track_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _platform_home(monkeypatch, tmp_path, daemon=_OLD_DAEMON)
    fake_script_channel(monkeypatch, before="0.4.5", after="0.4.6", track="internal")

    def unreadable(track: str, **_: object) -> updates.ChannelWheel:
        raise updates.UpdateProbeError(f"SHA256SUMS missing for track {track} (HTTP 404)")

    monkeypatch.setattr(updates, "resolve_channel_wheel", unreadable)
    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["availableVersion"] is None
    assert payload["availableError"] == "SHA256SUMS missing for track internal (HTTP 404)"
    assert payload["pendingRestartState"] == "waiting"


@pytest.mark.parametrize(
    ("installation", "kind"),
    (
        (updates.Installation(version="0.4.5", url=None, from_package_index=True), updates.INSTALL_KIND_INDEX),
        (updates.Installation(version="0.4.5", url="git+https://example.test/mobe.git", vcs=True), updates.INSTALL_KIND_VCS),
        (script_installation("0.4.5"), updates.INSTALL_KIND_LOCAL),
    ),
)
def test_status_json_reports_a_developer_install_without_reading_the_track(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    installation: updates.Installation,
    kind: str,
) -> None:
    _platform_home(monkeypatch, tmp_path, daemon=_OLD_DAEMON)
    monkeypatch.setattr(updates, "read_installation", lambda dist_name="mobe": installation)
    monkeypatch.setattr(updates, "read_install_receipt", lambda environ=None: None)

    def must_not_read(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a developer install must not read the update channel")

    monkeypatch.setattr(updates, "resolve_channel_wheel", must_not_read)
    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["installKind"] == kind
    assert payload["autoUpgradeEnabled"] is False
    assert payload["track"] is None
    assert payload["availableVersion"] is None
    assert payload["skipReason"] == updates.DEVELOPER_UPGRADE_HINTS[kind]


def test_human_status_on_the_platform_path_is_the_summary_not_a_dict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _platform_home(monkeypatch, tmp_path, daemon=_NEW_DAEMON)
    fake_script_channel(monkeypatch, before="0.4.6", after="0.4.6", track="internal")
    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status"])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("mobe daemon upgrade   automatic upgrade:")
    assert "'installed'" not in result.output
    assert "done: the running daemon already has 0.4.6" in result.output


def test_uv_not_found_failure_is_clearly_reported_in_upgrade_status(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import mobe.cli.commands.daemon.service as service_module

    _platform_home(monkeypatch, tmp_path, daemon=_OLD_DAEMON)
    fake_script_channel(monkeypatch, before="0.4.5", after="0.4.6", track="internal")
    last_run = {
        "ok": False,
        "at": "2026-12-24T15:17:02+00:00",
        "code": "UPGRADE_UV_NOT_FOUND",
        "error": "uv was not found on PATH or in /home/u/.local/bin; the installer uses these two places, so mobe cannot upgrade itself without one of them",
    }
    (tmp_path / "state" / "autoupdate-last.json").write_text(
        json.dumps(last_run), encoding="utf-8"
    )
    hint_line = "               uv was not found; run: mobe daemon service install --yes"

    monkeypatch.setattr(service_module, "installed_supervisor", lambda: (object(), object()))
    human_installed = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status"])
    assert human_installed.exit_code == 0, human_installed.output
    assert "failed: UPGRADE_UV_NOT_FOUND:" in human_installed.output
    assert hint_line in human_installed.output.splitlines()
    assert len(hint_line) <= 80

    monkeypatch.setattr(service_module, "installed_supervisor", lambda: None)
    human_unsupervised = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status"])
    assert human_unsupervised.exit_code == 0, human_unsupervised.output
    assert "failed: UPGRADE_UV_NOT_FOUND:" in human_unsupervised.output
    assert "mobe daemon service install" not in human_unsupervised.output

    as_json = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status", "--json"])
    assert as_json.exit_code == 0, as_json.output
    payload = json.loads(as_json.output)
    assert payload["lastRun"]["ok"] is False
    assert payload["lastRun"]["code"] == "UPGRADE_UV_NOT_FOUND"
    assert "uv was not found" in payload["lastRun"]["error"]


def test_upgrade_status_skips_service_check_when_last_run_is_not_uv_not_found(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import mobe.cli.commands.daemon.service as service_module

    _platform_home(monkeypatch, tmp_path, daemon=_NEW_DAEMON)
    fake_script_channel(monkeypatch, before="0.4.5", after="0.4.6", track="internal")

    def must_not_query() -> None:
        raise AssertionError("installed_supervisor must not run for ordinary status")

    monkeypatch.setattr(service_module, "installed_supervisor", must_not_query)
    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status"])
    assert result.exit_code == 0, result.output
    assert "mobe daemon service install" not in result.output


def test_upgrade_status_on_unsupported_service_platform_succeeds_without_hint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import mobe.cli.commands.daemon.service as service_module

    _platform_home(monkeypatch, tmp_path, daemon=_OLD_DAEMON)
    fake_script_channel(monkeypatch, before="0.4.5", after="0.4.6", track="internal")
    last_run = {
        "ok": False,
        "at": "2026-12-24T15:17:02+00:00",
        "code": "UPGRADE_UV_NOT_FOUND",
        "error": "uv was not found on PATH or in C:\\Users\\u\\.local\\bin",
    }
    (tmp_path / "state" / "autoupdate-last.json").write_text(
        json.dumps(last_run), encoding="utf-8"
    )

    def unsupported() -> str:
        raise service_module.ServicePlatformUnsupported("win32")

    monkeypatch.setattr(service_module, "_service_platform", unsupported)
    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status"])
    assert result.exit_code == 0, result.output
    assert "failed: UPGRADE_UV_NOT_FOUND:" in result.output
    assert "mobe daemon service install" not in result.output


def test_scheduled_autoupdate_run_uses_recorded_uv_or_records_uv_not_found(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import subprocess
    import mobe.cli.commands.upgrade.commands as upgrade_commands

    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(_cli_get_services(), "_mobe_home", lambda: tmp_path)
    monkeypatch.setattr(_cli_get_services(), "_state_dir", lambda: state)
    monkeypatch.setattr(_cli_get_services(), "require_initialized_mobe_home", lambda: None)
    monkeypatch.setattr(_cli_get_services(), "_lark_auth_timer_check", lambda: None)
    monkeypatch.setenv("MOBE_AUTOUPDATE_IN_PROCESS_CHILD", "1")
    monkeypatch.setenv("MOBE_PROXY", "direct")
    monkeypatch.setenv("MOBE_NETWORK_ISOLATED", "1")
    monkeypatch.setenv("MOBE_SERVICE_AUTOINSTALL", "0")
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))
    monkeypatch.delenv("UV_INSTALL_DIR", raising=False)
    fake_script_channel(monkeypatch, before="0.4.5", after="0.4.6", track="internal")
    monkeypatch.setattr(updates, "locate_uv", updates.installation.locate_uv)

    monkeypatch.setenv(updates.SERVICE_UV_PATH_ENV, str(tmp_path / "gone" / "uv"))
    failed = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "run", "--json"])
    assert failed.exit_code == 1
    recorded = json.loads((state / "autoupdate-last.json").read_text(encoding="utf-8"))
    assert recorded["ok"] is False
    assert recorded["code"] == "UPGRADE_UV_NOT_FOUND"
    assert "uv was not found" in recorded["error"]

    recorded_uv = tmp_path / "custom-uv-dir" / "uv"
    recorded_uv.parent.mkdir(parents=True)
    recorded_uv.write_text("#!/bin/sh\n", encoding="utf-8")
    recorded_uv.chmod(0o755)
    monkeypatch.setenv(updates.SERVICE_UV_PATH_ENV, str(recorded_uv))
    seen_uv: list[str] = []

    def fake_install(**kw):  # type: ignore[no-untyped-def]
        seen_uv.append(str(kw["uv"]))
        return (
            subprocess.CompletedProcess([kw["uv"]], 0, "installed", ""),
            updates.Installation(version="0.4.6", url=None),
        )

    monkeypatch.setattr(
        updates,
        "uv_tool_dir_guard",
        lambda **_kw: {"allowed": True, "toolDir": str(tmp_path / "tools"), "toolDirSource": "test", "sysPrefix": str(tmp_path / "tools" / "mobe")},
    )
    monkeypatch.setattr(upgrade_commands, "_install_channel_wheel", fake_install)
    monkeypatch.setattr(_cli_get_services(), "_running_daemon_before_upgrade", lambda _v: None)
    monkeypatch.setattr(upgrade_commands, "_run_upgrade_steps", lambda _s: {"steps": [], "pending": []})
    monkeypatch.setattr(_cli_owner_1, "apply_pending_restart_when_idle", lambda _fn: {"scheduled": False})

    succeeded = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "run", "--json"])
    assert succeeded.exit_code == 0, succeeded.output
    assert seen_uv == [str(recorded_uv)]
    ok_record = json.loads((state / "autoupdate-last.json").read_text(encoding="utf-8"))
    assert ok_record["ok"] is True


def test_upgrade_status_uses_windows_v2_manifest_reader(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import io
    import platform as _platform
    import urllib.error

    _platform_home(monkeypatch, tmp_path, daemon=_OLD_DAEMON)
    fake_script_channel(monkeypatch, before="0.5.6.3", after="0.5.6.4", track="stable")
    seen: list[str] = []
    manifest_v2 = f"{'ab' * 32}  mobe-0.5.6.4-cp312-abi3-win_amd64.whl\n"
    manifest_v1 = f"{'cd' * 32}  mobe-0.5.5.7-cp312-abi3-win_amd64.whl\n"

    def opener_v2(url: str, timeout: float) -> io.BytesIO:
        del timeout
        seen.append(url)
        return io.BytesIO(manifest_v2.encode("utf-8"))

    monkeypatch.setattr(_platform, "system", lambda: "Windows")
    monkeypatch.setattr(_platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(updates.channel, "_default_opener", opener_v2)
    monkeypatch.setattr(updates, "resolve_channel_wheel", updates.channel.resolve_channel_wheel)

    res_v2 = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status", "--json"])
    assert res_v2.exit_code == 0, res_v2.output
    p_v2 = json.loads(res_v2.output)
    assert p_v2["availableVersion"] == "0.5.6.4"
    assert p_v2["availableDecision"] == "upgrade"
    assert seen == ["https://dl.hyprial.com/wheel/stable/SHA256SUMS.v2"]

    seen.clear()

    def opener_fallback(url: str, timeout: float) -> io.BytesIO:
        del timeout
        seen.append(url)
        if url.endswith("/SHA256SUMS.v2"):
            raise urllib.error.HTTPError(url, 404, "missing", {}, None)  # type: ignore[arg-type]
        return io.BytesIO(manifest_v1.encode("utf-8"))

    monkeypatch.setattr(updates.channel, "_default_opener", opener_fallback)
    res_fb = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status", "--json"])
    assert res_fb.exit_code == 0, res_fb.output
    p_fb = json.loads(res_fb.output)
    assert p_fb["availableVersion"] == "0.5.5.7"
    assert p_fb["availableDecision"] == "downgrade"
    assert seen == [
        "https://dl.hyprial.com/wheel/stable/SHA256SUMS.v2",
        "https://dl.hyprial.com/wheel/stable/SHA256SUMS",
    ]
