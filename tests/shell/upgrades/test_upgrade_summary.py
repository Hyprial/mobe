"""``mobe daemon upgrade`` prints a short conclusion; ``--json`` keeps the detail.

Issue #1454 (F12, F15): a successful upgrade used to print about 80 generic
lines, among them a ``gui: GUI_UNAVAILABLE`` block left by the retired paired
GUI payload (KP-414).  The retired step is gone and the human view is a summary.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.shell.cli.installation.restart.support import _fake_upgrade
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.upgrade.commands import render_upgrade_summary
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)


def _upgraded(**overrides: object) -> dict[str, object]:
    result: dict[str, object] = {
        "ok": True,
        "upgraded": True,
        "track": "internal",
        "installedVersion": "0.5.6.2",
        "resolvedVersion": "0.5.6.3",
        "resolvedSha256": "e" * 64,
        "restartRequired": False,
        "restart": {
            "attempted": True,
            "restarted": True,
            "confirmed": True,
            "after": {"pid": 2, "epoch": "new", "version": "0.5.6.3"},
        },
        "selfCheck": {"ok": True},
        "upgradeSteps": {"steps": [], "pending": []},
    }
    result.update(overrides)
    return result


def test_json_result_no_longer_carries_the_retired_gui_block(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_upgrade(monkeypatch, tmp_path)

    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["upgraded"] is True
    assert "gui" not in payload
    assert payload["resolvedSha256"]
    assert not (tmp_path / "home" / "apps").exists()


def test_human_output_is_a_short_conclusion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_upgrade(monkeypatch, tmp_path)

    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade"])

    assert result.exit_code == 0, result.output
    lines = result.stdout.strip().splitlines()
    assert lines[0] == "Upgraded mobe 0.4.0.dev1 -> 0.4.0.dev2 (track nightly)."
    assert len(lines) <= 6, result.stdout
    assert "GUI_UNAVAILABLE" not in result.stdout
    assert "sha256" not in result.stdout.lower()
    assert "resolvedWheel" not in result.stdout
    assert "mobe daemon upgrade --json" in result.stdout


def test_confirmed_restart_reads_as_restarted() -> None:
    text = render_upgrade_summary(_upgraded())

    assert text.splitlines() == [
        "Upgraded mobe 0.5.6.2 -> 0.5.6.3 (track internal).",
        "Background service restarted on 0.5.6.3.",
        "Details: mobe daemon upgrade --json",
    ]


def test_unconfirmed_restart_is_not_reported_as_done() -> None:
    text = render_upgrade_summary(
        _upgraded(
            restart={
                "attempted": True,
                "restarted": True,
                "confirmed": False,
                "after": {"version": "0.5.6.3"},
                "followUp": {"outcome": "still-starting", "pendingConnectors": 2},
            }
        )
    )

    assert "Background service restarted on 0.5.6.3." not in text
    assert (
        "Background service restarted on 0.5.6.3 and is still starting "
        "(2 connectors not back yet); check with: mobe daemon status"
    ) in text


def test_failed_self_check_and_pending_steps_are_named() -> None:
    text = render_upgrade_summary(
        _upgraded(
            selfCheck={"ok": False, "detail": "`mobe version` printed non-JSON"},
            upgradeSteps={"steps": [], "pending": ["org-membership-v1"]},
        )
    )

    assert "Self-check failed: `mobe version` printed non-JSON" in text
    assert (
        "Upgrade steps still pending: org-membership-v1; run: mobe doctor --fix" in text
    )


@pytest.mark.parametrize(
    ("restart", "restart_required", "expected"),
    (
        (
            {"attempted": False, "awaitingConfirmation": True,
             "reason": "installed; the daemon restarts onto it when no agent turn is open"},
            True,
            "Background service: installed; the daemon restarts onto it when no agent turn is open.",
        ),
        (
            {"attempted": False, "reason": "restart disabled by --no-restart"},
            True,
            "Background service still runs the previous version; restart it with: mobe daemon restart",
        ),
        (
            {"attempted": False, "reason": "daemon was not running; restart skipped"},
            False,
            "Background service: daemon was not running; restart skipped.",
        ),
    ),
)
def test_restart_outcomes_without_a_restart(
    restart: dict[str, object], restart_required: bool, expected: str
) -> None:
    text = render_upgrade_summary(
        _upgraded(restart=restart, restartRequired=restart_required)
    )

    assert expected in text.splitlines()


def test_no_op_and_declined_downgrade() -> None:
    current = render_upgrade_summary(
        {"ok": True, "upgraded": False, "track": "stable", "installedVersion": "0.5.6.3",
         "reason": "already at the track's wheel", "restart": {"attempted": False}}
    )
    declined = render_upgrade_summary(
        {"ok": True, "upgraded": False, "declinedDowngrade": True, "track": "stable",
         "installedVersion": "0.5.6.3", "reason": "track stable offers 0.5.6.1, older",
         "restart": {"attempted": False}}
    )

    assert current.splitlines()[0] == "mobe 0.5.6.3 is already up to date (track stable)."
    assert declined.splitlines()[0] == "Not upgraded: track stable offers 0.5.6.1, older."


def _setup_current_channel(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    version: str = "0.5.6.3",
    pending: dict[str, object] | None = None,
    last_run: dict[str, object] | None = None,
    receipt_time: str | None = "2026-12-24T00:00:00Z",
) -> None:
    import dataclasses

    import mobe.core.app.updates as updates
    from mobe.cli.commands.common.services import get_services
    from mobe.core.app.autoupdate import LAST_RUN_FILENAME
    from mobe.core.app.updates.pending import write_pending_restart
    from tests.support.upgrade_channel import fake_script_channel, script_receipt

    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    services = get_services()
    monkeypatch.setattr(services, "require_initialized_mobe_home", lambda: None)
    monkeypatch.setattr(services, "_state_dir", lambda: state_dir)
    monkeypatch.setattr(
        "mobe.cli.commands.upgrade.commands._restart_daemon_onto_install",
        lambda *args, **kwargs: pytest.fail("manual upgrade must not restart on its own when wheel is current"),
    )
    fake_script_channel(monkeypatch, before=version, after=version)
    installed = script_receipt(version)
    install = {**installed.record["install"], **({"installed_at": receipt_time} if receipt_time else {})}
    installed = dataclasses.replace(installed, record={**installed.record, "install": install})
    monkeypatch.setattr(updates, "read_install_receipt", lambda environ=None: installed)
    monkeypatch.setattr(
        updates,
        "resolve_channel_wheel",
        lambda track, **_: updates.ChannelWheel(
            track=track,
            url="https://dl.hyprial.com/wheel/internal/mobe.whl",
            name=installed.wheel_asset_name,
            sha256=installed.wheel_sha256,
            version=version,
        ),
    )
    if pending is not None:
        write_pending_restart(state_dir, pending)
    if last_run is not None:
        (state_dir / LAST_RUN_FILENAME).write_text(json.dumps(last_run), encoding="utf-8")


def test_current_wheel_with_old_daemon_and_unread_reports_pending_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mobe.cli.commands.common.services import get_services

    _setup_current_channel(
        monkeypatch,
        tmp_path,
        version="0.5.6.3",
        pending={"version": "0.5.6.3", "before": {"pid": 100, "epoch": "old-ep", "version": "0.5.6.2"}},
        last_run={
            "ok": True,
            "resolvedVersion": "0.5.6.3",
            "autoRestart": {
                "scheduled": False,
                "reason": "1 agent(s) have an open turn or queued messages",
                "busy": [{"name": "worker", "openTurnStartedAtMs": None, "pendingCount": 1}],
            },
        },
    )
    monkeypatch.setattr(
        get_services(),
        "_daemon_probe",
        lambda timeout=1.0: {"running": True, "pid": 100, "epoch": "old-ep", "version": "0.5.6.2"},
    )

    result = get_services()._perform_upgrade(force=False)
    text = render_upgrade_summary(result)

    assert result["ok"] is True
    assert result["upgraded"] is False
    assert result["restartRequired"] is True
    assert result["daemonVersion"] == "0.5.6.2"
    assert result["restartHint"] == "mobe daemon upgrade apply"
    assert "0.5.6.3" in text and "0.5.6.2" in text
    assert "1 agent(s) have unread messages" in text
    assert "mobe daemon upgrade apply" in text


def test_current_wheel_with_old_daemon_and_open_turn_and_unread_explains_both(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mobe.cli.commands.common.services import get_services

    _setup_current_channel(
        monkeypatch,
        tmp_path,
        version="0.5.6.3",
        pending={"version": "0.5.6.3", "before": {"pid": 100, "epoch": "old-ep", "version": "0.5.6.2"}},
        last_run={
            "ok": True,
            "resolvedVersion": "0.5.6.3",
            "autoRestart": {
                "scheduled": False,
                "busy": [
                    {"name": "a1", "openTurnStartedAtMs": 1700000000000, "pendingCount": 0},
                    {"name": "a2", "openTurnStartedAtMs": None, "pendingCount": 2},
                ],
            },
        },
    )
    monkeypatch.setattr(
        get_services(),
        "_daemon_probe",
        lambda timeout=1.0: {"running": True, "pid": 100, "epoch": "old-ep", "version": "0.5.6.2"},
    )

    result = get_services()._perform_upgrade(force=False)
    text = render_upgrade_summary(result)

    assert result["restartRequired"] is True
    assert "2 agent(s) are busy" in text
    assert "1 handling a turn" in text
    assert "1 with unread messages" in text


def test_current_wheel_with_old_daemon_and_no_last_run_does_not_guess_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mobe.cli.commands.common.services import get_services

    _setup_current_channel(
        monkeypatch,
        tmp_path,
        version="0.5.6.3",
        pending=None,
        last_run=None,
    )
    monkeypatch.setattr(
        get_services(),
        "_daemon_probe",
        lambda timeout=1.0: {"running": True, "pid": 100, "epoch": "old-ep", "version": "0.5.6.2"},
    )

    result = get_services()._perform_upgrade(force=False)
    text = render_upgrade_summary(result)

    assert result["restartRequired"] is True
    assert result["restartHint"] == "mobe daemon restart"
    assert "reason could not be determined" in result["restart"]["reason"]
    assert "reason could not be determined" in text
    assert "mobe daemon restart" in text


def test_current_wheel_with_daemon_already_on_new_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mobe.cli.commands.common.services import get_services

    _setup_current_channel(monkeypatch, tmp_path, version="0.5.6.3")
    monkeypatch.setattr(
        get_services(),
        "_daemon_probe",
        lambda timeout=1.0: {"running": True, "pid": 200, "epoch": "new-ep", "version": "0.5.6.3"},
    )

    result = get_services()._perform_upgrade(force=False)
    text = render_upgrade_summary(result)

    assert result["upgraded"] is False
    assert result["restartRequired"] is False
    assert result["daemonVersion"] == "0.5.6.3"
    assert "already up to date" in text
    assert "already running 0.5.6.3" in text


def test_current_wheel_with_daemon_explicitly_not_running(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mobe.cli.commands.common.services import get_services

    _setup_current_channel(monkeypatch, tmp_path, version="0.5.6.3")
    monkeypatch.setattr(
        get_services(),
        "_daemon_probe",
        lambda timeout=1.0: {"running": False},
    )

    result = get_services()._perform_upgrade(force=False)
    text = render_upgrade_summary(result)

    assert result["upgraded"] is False
    assert result["restartRequired"] is False
    assert result["daemonRunning"] is False
    assert "not running" in text


@pytest.mark.parametrize("has_pending", [True, False])
def test_current_wheel_with_daemon_unavailable_does_not_claim_not_running(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, has_pending: bool
) -> None:
    from mobe.cli.commands.common.services import get_services
    from mobe.kernel import ipc_errors

    _setup_current_channel(
        monkeypatch,
        tmp_path,
        version="0.5.6.3",
        pending=(
            {"version": "0.5.6.3", "before": {"pid": 100, "epoch": "old-ep", "version": "0.5.6.2"}}
            if has_pending
            else None
        ),
    )
    monkeypatch.setattr(
        get_services(),
        "_daemon_probe",
        lambda timeout=1.0: (_ for _ in ()).throw(ipc_errors.DaemonUnavailableError("connect failed")),
    )

    result = get_services()._perform_upgrade(force=False)
    text = render_upgrade_summary(result)

    assert result["upgraded"] is False
    assert "daemonRunning" not in result
    assert result["daemonUnreachable"] is True
    assert result["restartRequired"] is has_pending
    assert result["restartHint"] == "mobe daemon status"
    assert "did not respond and may be stopped" in text
    assert "next start will use the installed version" in text
    assert "mobe daemon status" in text


@pytest.mark.parametrize("has_pending", [True, False])
def test_current_wheel_with_unreadable_daemon_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, has_pending: bool
) -> None:
    from mobe.cli.commands.common.services import get_services
    from mobe.kernel import ipc_errors

    _setup_current_channel(
        monkeypatch,
        tmp_path,
        version="0.5.6.3",
        pending={"version": "0.5.6.3", "before": {"pid": 100, "epoch": "old-ep", "version": "0.5.6.2"}} if has_pending else None,
    )
    monkeypatch.setattr(
        get_services(),
        "_daemon_probe",
        lambda timeout=1.0: (_ for _ in ()).throw(ipc_errors.IpcTimeoutError("timed out")),
    )

    result = get_services()._perform_upgrade(force=False)
    text = render_upgrade_summary(result)

    assert result["upgraded"] is False
    assert result["daemonVersionUnreadable"] is True
    assert result["restartRequired"] is has_pending
    assert "could not be read" in text
    assert "already up to date" not in text
    expected_cmd = "mobe daemon upgrade apply" if has_pending else "mobe daemon status"
    assert expected_cmd in text


@pytest.mark.parametrize("has_pending", [True, False])
def test_current_wheel_with_running_daemon_missing_version_field_reports_unreadable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, has_pending: bool
) -> None:
    from mobe.cli.commands.common.services import get_services

    _setup_current_channel(
        monkeypatch,
        tmp_path,
        version="0.5.6.3",
        pending={"version": "0.5.6.3", "before": {"pid": 100, "epoch": "old-ep", "version": "0.5.6.2"}} if has_pending else None,
    )
    monkeypatch.setattr(
        get_services(),
        "_daemon_probe",
        lambda timeout=1.0: {"running": True, "pid": 200, "epoch": "new-ep"},
    )

    result = get_services()._perform_upgrade(force=False)
    text = render_upgrade_summary(result)

    assert result["daemonVersionUnreadable"] is True
    assert result["restartRequired"] is has_pending
    assert "could not be read" in text
    expected_cmd = "mobe daemon upgrade apply" if has_pending else "mobe daemon status"
    assert expected_cmd in text


def test_current_wheel_with_stale_last_run_does_not_quote_old_busy_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mobe.cli.commands.common.services import get_services

    _setup_current_channel(
        monkeypatch,
        tmp_path,
        version="0.5.6.3",
        pending={"version": "0.5.6.3", "before": {"pid": 100, "epoch": "old-ep", "version": "0.5.6.2"}},
        last_run={
            "ok": True,
            "resolvedVersion": "0.5.6.1",
            "autoRestart": {
                "scheduled": False,
                "busy": [{"name": "stale", "openTurnStartedAtMs": None, "pendingCount": 9}],
            },
        },
    )
    monkeypatch.setattr(
        get_services(),
        "_daemon_probe",
        lambda timeout=1.0: {"running": True, "pid": 100, "epoch": "old-ep", "version": "0.5.6.2"},
    )

    result = get_services()._perform_upgrade(force=False)
    text = render_upgrade_summary(result)

    assert result["restartRequired"] is True
    assert "9 agent" not in text
    assert "reason could not be determined" in text


def test_cli_json_and_human_output_for_pending_restart_on_current_wheel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mobe.cli.commands.common.services import get_services

    _setup_current_channel(
        monkeypatch,
        tmp_path,
        version="0.5.6.3",
        pending={"version": "0.5.6.3", "before": {"pid": 100, "epoch": "old-ep", "version": "0.5.6.2"}},
        last_run={
            "ok": True,
            "resolvedVersion": "0.5.6.3",
            "autoRestart": {
                "scheduled": False,
                "busy": [{"name": "worker", "openTurnStartedAtMs": None, "pendingCount": 1}],
            },
        },
    )
    monkeypatch.setattr(
        get_services(),
        "_daemon_probe",
        lambda timeout=1.0: {"running": True, "pid": 100, "epoch": "old-ep", "version": "0.5.6.2"},
    )
    monkeypatch.setattr(
        "mobe.cli.commands.upgrade.commands._run_upgrade_steps",
        lambda _services: {"steps": [], "pending": []},
    )
    monkeypatch.setattr(
        "mobe.daemon.run_self_check",
        lambda: type("SelfCheck", (), {"to_json": lambda self: {"ok": True}})(),
    )

    json_run = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "--json"])
    assert json_run.exit_code == 0, json_run.output
    payload = json.loads(json_run.stdout)
    assert payload["ok"] is True
    assert payload["upgraded"] is False
    assert payload["restartRequired"] is True
    assert payload["daemonVersion"] == "0.5.6.2"
    assert payload["restartHint"] == "mobe daemon upgrade apply"

    human_run = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade"])
    assert human_run.exit_code == 0, human_run.output
    assert "0.5.6.3" in human_run.stdout and "0.5.6.2" in human_run.stdout
    assert "1 agent(s) have unread messages" in human_run.stdout
    assert "mobe daemon upgrade apply" in human_run.stdout


@pytest.mark.parametrize("unreadable", [False, True])
def test_current_wheel_with_mismatched_pending_restart_recommends_daemon_restart_not_apply(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, unreadable: bool
) -> None:
    from mobe.cli.commands.common.services import get_services
    from mobe.kernel import ipc_errors

    _setup_current_channel(
        monkeypatch,
        tmp_path,
        version="0.5.6.3",
        pending={"version": "0.5.6.2", "installedAt": "2026-12-23T00:00:00+00:00", "before": {"pid": 100, "epoch": "old-ep", "version": "0.5.6.1"}},
    )
    if unreadable:
        monkeypatch.setattr(
            get_services(),
            "_daemon_probe",
            lambda timeout=1.0: (_ for _ in ()).throw(ipc_errors.IpcTimeoutError("timed out")),
        )
    else:
        monkeypatch.setattr(
            get_services(),
            "_daemon_probe",
            lambda timeout=1.0: {"running": True, "pid": 100, "epoch": "old-ep", "version": "0.5.6.1"},
        )

    result = get_services()._perform_upgrade(force=False)
    text = render_upgrade_summary(result)

    assert result["restartRequired"] is True
    expected_hint = "mobe daemon status" if unreadable else "mobe daemon restart"
    assert result["restartHint"] == expected_hint
    assert expected_hint in text
    assert "mobe daemon upgrade apply" not in text
    assert (tmp_path / "state" / "autoupdate-pending-restart.json").is_file()


def test_current_wheel_same_version_reinstall_waiting_says_previous_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mobe.cli.commands.common.services import get_services

    _setup_current_channel(
        monkeypatch,
        tmp_path,
        version="0.5.6.3",
        pending={"version": "0.5.6.3", "before": {"pid": 100, "epoch": "old-ep", "version": "0.5.6.3"}},
    )
    monkeypatch.setattr(
        get_services(),
        "_daemon_probe",
        lambda timeout=1.0: {"running": True, "pid": 100, "epoch": "old-ep", "version": "0.5.6.3"},
    )

    result = get_services()._perform_upgrade(force=False)
    text = render_upgrade_summary(result)

    assert result["restartRequired"] is True
    assert result["restartHint"] == "mobe daemon upgrade apply"
    assert "still on 0.5.6.3" not in result["reason"]
    assert "still on 0.5.6.3" not in text
    assert "started before the install" in result["reason"]
    assert "started before the install" in text
    assert "mobe daemon upgrade apply" in text


def test_current_wheel_pending_verdict_unverified_is_not_reported_as_up_to_date(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mobe.cli.commands.common.services import get_services

    _setup_current_channel(
        monkeypatch,
        tmp_path,
        version="0.5.6.3",
        pending={"version": "0.5.6.3", "before": {"pid": 100, "epoch": "old-ep", "version": "0.5.6.2"}},
    )
    monkeypatch.setattr(
        get_services(),
        "_daemon_probe",
        lambda timeout=1.0: {"running": True, "pid": 200, "version": "0.5.6.3"},
    )

    result = get_services()._perform_upgrade(force=False)
    text = render_upgrade_summary(result)

    assert result["daemonVersionUnreadable"] is True
    assert result["restartRequired"] is True
    assert result["restartHint"] == "mobe daemon upgrade apply"
    assert "already up to date" not in text
    assert "mobe daemon upgrade apply" in text


def test_scheduled_second_run_preserves_restart_required_defers_while_busy_then_applies_and_reconciles(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import mobe.core.app.updates as updates
    from mobe.cli.commands.common.services import get_services
    from mobe.core.app.autoupdate import read_last_run, reconcile_serving_restart
    from mobe.core.app.updates.pending import PENDING_RESTART_FILE
    from tests.support.upgrade_channel import (
        channel_wheel,
        fake_script_channel,
        fake_uv_tool_install,
        script_installation,
        script_receipt,
    )

    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    tools_dir = tmp_path / "tools"
    tools_dir.mkdir(parents=True, exist_ok=True)
    fake_uv_tool_install(monkeypatch, tools_dir)
    services = get_services()
    monkeypatch.setenv("MOBE_AUTOUPDATE_IN_PROCESS_CHILD", "1")
    monkeypatch.setattr(services, "require_initialized_mobe_home", lambda: None)
    monkeypatch.setattr(services, "_state_dir", lambda: state_dir)
    monkeypatch.setattr(services, "_prime_post_install_restart_imports", lambda: None)
    monkeypatch.setattr(
        "mobe.cli.commands.upgrade.commands._run_upgrade_steps",
        lambda _services: {"steps": [], "pending": []},
    )
    monkeypatch.setattr(
        "mobe.daemon.run_self_check",
        lambda: type("SelfCheck", (), {"to_json": lambda self: {"ok": True}})(),
    )

    channel = fake_script_channel(monkeypatch, before="0.5.6.2", after="0.5.6.3")
    monkeypatch.setattr(
        "mobe.cli.commands.common.pending_restart._run_uv_install",
        lambda *args, **kwargs: type("Completed", (), {"stdout": "installed\n"})(),
    )
    monkeypatch.setattr(
        "mobe.cli.commands.common.pending_restart._record_install",
        lambda root, wheel: updates.write_install_receipt(
            track=wheel.track,
            wheel_asset_name=wheel.name,
            wheel_sha256=wheel.sha256,
            installed_version=wheel.version,
            tool_dir=str(root),
        ),
    )

    daemon_state = {"running": True, "pid": 100, "epoch": "old-ep", "version": "0.5.6.2"}
    monkeypatch.setattr(services, "_daemon_probe", lambda timeout=1.0: dict(daemon_state))
    monkeypatch.setattr(
        services,
        "_running_daemon_before_upgrade",
        lambda _ver: {"pid": daemon_state["pid"], "epoch": daemon_state["epoch"], "version": daemon_state["version"]},
    )

    pending_unread = [1]
    monkeypatch.setattr(
        "mobe.cli.commands.common.support._daemon_request",
        lambda method, *args, **kwargs: (
            {"actors": [{"name": "worker", "openTurnStartedAtMs": None, "pendingCount": pending_unread[0]}]}
            if method == "top.snapshot"
            else {"ok": True}
        ),
    )

    spawn_calls: list[Path] = []
    monkeypatch.setattr(
        updates,
        "spawn_pending_restart",
        lambda sd: (spawn_calls.append(sd) or 4321),
    )

    run1 = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "run", "--json"])
    assert run1.exit_code == 0, run1.output
    last1 = read_last_run(state_dir)
    assert last1 is not None
    assert last1["restartRequired"] is True
    assert last1["autoRestart"]["scheduled"] is False
    assert spawn_calls == []
    assert (state_dir / PENDING_RESTART_FILE).is_file()

    installed_wheel = channel_wheel("0.5.6.3")
    installed_receipt = script_receipt("0.5.6.3", sha256=installed_wheel.sha256)
    monkeypatch.setattr(updates, "read_installation", lambda: script_installation("0.5.6.3"))
    monkeypatch.setattr(updates, "read_install_receipt", lambda: installed_receipt)
    monkeypatch.setattr(updates, "resolve_channel_wheel", lambda track, **_: installed_wheel)

    run2_busy = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "run", "--json"])
    assert run2_busy.exit_code == 0, run2_busy.output
    last2_busy = read_last_run(state_dir)
    assert last2_busy is not None
    assert last2_busy["restartRequired"] is True
    assert last2_busy["autoRestart"]["scheduled"] is False
    assert spawn_calls == []
    assert len(channel.downloads) == 1

    pending_unread[0] = 0
    run2_idle = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "run", "--json"])
    assert run2_idle.exit_code == 0, run2_idle.output
    last2_idle = read_last_run(state_dir)
    assert last2_idle is not None
    assert last2_idle["restartRequired"] is True
    assert last2_idle["autoRestart"]["scheduled"] is True
    assert spawn_calls == [state_dir]

    reconcile_serving_restart(state_dir, {"pid": 200, "epoch": "new-ep", "version": "0.5.6.3"})
    settled = read_last_run(state_dir)
    assert settled is not None
    assert settled["restartRequired"] is False
    assert settled["upgraded"] is True
    assert settled["restart"]["restarted"] is True
    assert settled["restart"]["awaitingConfirmation"] is False
    assert settled["restartConfirmation"]["via"] == "daemon startup"
    assert not (state_dir / PENDING_RESTART_FILE).exists()


def test_superseded_pending_five_step_recovery_via_restart_and_via_apply(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mobe.cli.commands.common.services import get_services
    from mobe.cli.commands.upgrade.autoupdate import _render_autoupdate_status
    from mobe.core.app.updates.pending import PENDING_RESTART_FILE, write_pending_restart
    from mobe.kernel import DaemonLaunchResult

    superseded_pending = {
        "version": "0.5.6.2",
        "installedAt": "2026-12-23T00:00:00+00:00",
        "before": {"pid": 100, "epoch": "old-ep", "version": "0.5.6.1"},
    }
    _setup_current_channel(monkeypatch, tmp_path, version="0.5.6.3", pending=superseded_pending)
    state_dir = tmp_path / "state"
    services = get_services()
    daemon_state = {"running": True, "pid": 100, "epoch": "old-ep", "version": "0.5.6.1"}
    monkeypatch.setattr(services, "_daemon_probe", lambda timeout=1.0: dict(daemon_state))
    monkeypatch.setattr(
        services,
        "_running_daemon_before_upgrade",
        lambda _ver: {"pid": daemon_state["pid"], "epoch": daemon_state["epoch"], "version": daemon_state["version"]},
    )
    monkeypatch.setattr(
        "mobe.cli.commands.upgrade.commands._run_upgrade_steps",
        lambda _services: {"steps": [], "pending": []},
    )
    monkeypatch.setattr(
        "mobe.cli.commands.common.support.request_upgrade_steps",
        lambda _services, **_kw: {"steps": [], "pending": []},
    )
    monkeypatch.setattr(
        "mobe.cli.commands.common.support._daemon_request",
        lambda method, *args, **kwargs: (
            {"daemon": dict(daemon_state), "agents": [], "connectors": []}
            if method == "ps"
            else {"running": True, "active": False, "pending": False}
        ),
    )

    upgrade_before = services._perform_upgrade(force=False)
    assert upgrade_before["restartRequired"] is True
    assert upgrade_before["restartHint"] == "mobe daemon restart"

    status_before_run = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status", "--json"])
    assert status_before_run.exit_code == 0, status_before_run.output
    status_before = json.loads(status_before_run.stdout)
    assert status_before["restartRequired"] is True
    assert status_before["pendingRestartState"] == "waiting"
    assert status_before["restartHint"] == "mobe daemon restart"
    rendered_before = _render_autoupdate_status(status_before)
    assert "mobe daemon restart" in rendered_before
    assert "mobe daemon upgrade apply" not in rendered_before

    def fake_restart(result_box, **_kw):
        daemon_state.update(pid=200, epoch="new-ep", version="0.5.6.3")
        return DaemonLaunchResult.launched({**daemon_state, "phase": "ready"})

    monkeypatch.setattr("mobe.cli.commands.daemon.restart.restart_daemon", fake_restart)
    restart_run = CliRunner().invoke(_cli_root_app, ["daemon", "restart", "--yes", "--json"])
    assert restart_run.exit_code == 0, restart_run.output
    assert not (state_dir / PENDING_RESTART_FILE).exists()

    status_after_run = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status", "--json"])
    assert status_after_run.exit_code == 0, status_after_run.output
    status_after = json.loads(status_after_run.stdout)
    assert status_after["restartRequired"] is False
    assert status_after["pendingRestart"] is None

    apply_after_run = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "apply", "--json"])
    assert apply_after_run.exit_code == 0, apply_after_run.output
    assert json.loads(apply_after_run.stdout)["reason"] == "no pending restart"

    write_pending_restart(state_dir, superseded_pending)
    status_already_new = json.loads(
        CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status", "--json"]).stdout
    )
    assert status_already_new["pendingRestartState"] == "applied"
    assert status_already_new["restartRequired"] is False

    apply_clears_run = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "apply", "--json"])
    assert apply_clears_run.exit_code == 0, apply_clears_run.output
    apply_clears = json.loads(apply_clears_run.stdout)
    assert apply_clears["ok"] is True
    assert apply_clears["restarted"] is False
    assert not (state_dir / PENDING_RESTART_FILE).exists()


@pytest.mark.parametrize("receipt_time", ["2026-12-22T00:00:00Z", "2026-12-23T00:00:00Z", "not a time", None])
def test_receipt_that_is_not_newer_never_hides_an_owed_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, receipt_time: str | None
) -> None:
    from mobe.cli.commands.common.pending_restart import _pending_restart_verdict

    pending = {
        "version": "0.5.6.3",
        "installedAt": "2026-12-23T00:00:00+00:00",
        "before": {"pid": 100, "epoch": "old-ep", "version": "0.5.6.2"},
    }
    _setup_current_channel(monkeypatch, tmp_path, version="0.5.6.2", pending=pending, receipt_time=receipt_time)
    old_daemon = {"running": True, "pid": 100, "epoch": "old-ep", "version": "0.5.6.2"}
    new_daemon = {"running": True, "pid": 200, "epoch": "new-ep", "version": "0.5.6.3"}

    assert _pending_restart_verdict(pending, old_daemon) == "waiting"
    assert _pending_restart_verdict(pending, new_daemon) == "applied"


def test_superseded_pending_not_cleared_when_replaced_before_clear(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mobe.cli.commands.common.services import get_services
    from mobe.core.app.updates.pending import read_pending_restart, write_pending_restart

    old_pending = {"version": "0.5.6.2", "installedAt": "2026-12-23T00:00:00+00:00", "before": {"pid": 100, "epoch": "old-ep", "version": "0.5.6.1"}}
    new_pending = {"version": "0.5.6.4", "before": {"pid": 200, "epoch": "new-ep", "version": "0.5.6.3"}}
    _setup_current_channel(monkeypatch, tmp_path, version="0.5.6.3", pending=old_pending)
    state_dir = tmp_path / "state"
    services = get_services()
    monkeypatch.setattr(
        "mobe.cli.commands.upgrade.commands._run_upgrade_steps",
        lambda _services: {"steps": [], "pending": []},
    )

    def probe_and_replace(_ver: str) -> dict[str, object]:
        write_pending_restart(state_dir, new_pending)
        return {"pid": 200, "epoch": "new-ep", "version": "0.5.6.3"}

    monkeypatch.setattr(services, "_running_daemon_before_upgrade", probe_and_replace)

    apply_run = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "apply", "--json"])
    assert apply_run.exit_code == 0, apply_run.output
    assert read_pending_restart(state_dir) == new_pending


def test_scheduled_second_run_keeps_restart_required_true_when_daemon_unavailable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mobe.cli.commands.common.services import get_services
    from mobe.core.app.autoupdate import read_last_run
    from mobe.kernel import ipc_errors

    _setup_current_channel(
        monkeypatch,
        tmp_path,
        version="0.5.6.3",
        pending={"version": "0.5.6.3", "before": {"pid": 100, "epoch": "old-ep", "version": "0.5.6.2"}},
    )
    state_dir = tmp_path / "state"
    services = get_services()
    monkeypatch.setenv("MOBE_AUTOUPDATE_IN_PROCESS_CHILD", "1")
    monkeypatch.setattr(
        services,
        "_daemon_probe",
        lambda timeout=1.0: (_ for _ in ()).throw(ipc_errors.DaemonUnavailableError("connect failed")),
    )
    monkeypatch.setattr(
        "mobe.cli.commands.upgrade.commands._run_upgrade_steps",
        lambda _services: {"steps": [], "pending": []},
    )
    monkeypatch.setattr(
        "mobe.daemon.run_self_check",
        lambda: type("SelfCheck", (), {"to_json": lambda self: {"ok": True}})(),
    )
    monkeypatch.setattr(
        "mobe.cli.commands.common.support._daemon_request",
        lambda method, *args, **kwargs: (_ for _ in ()).throw(ipc_errors.DaemonUnavailableError("connect failed")),
    )

    run2 = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "run", "--json"])
    assert run2.exit_code == 0, run2.output
    last = read_last_run(state_dir)
    assert last is not None
    assert last["restartRequired"] is True
