"""The timer installs and records a pending restart; ``apply`` performs it.

2026-09-23: a restart gated on a 3-second notice receipt was blocked and then
forgotten, leaving the daemon on old code.  Since then the install records a
pending restart (nothing is sent to any IM) and ``mobe daemon upgrade apply``
applies it.  Since 2026-12-10 the timer starts that same ``apply`` by itself
when no agent turn is open (``test_auto_restart_when_idle.py``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mobe.kernel import ipc_errors

from mobe.core.app.autoupdate import read_last_run, write_last_run
from tests.shell.cli.installation.restart.support import _fake_upgrade
from tests.support.upgrade_channel import channel_wheel
from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.common.services import get_services as _cli_get_services
from mobe.core.app.updates.pending import PENDING_RESTART_FILE
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)


def _pending(tmp_path: Path) -> Path:
    return tmp_path / "state" / PENDING_RESTART_FILE


def test_the_timer_installs_without_restarting_and_records_the_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events = _fake_upgrade(monkeypatch, tmp_path)

    result = _cli_get_services()._perform_upgrade(force=False, restart=False, awaiting_confirmation=True)

    assert result["upgraded"] is True
    assert result["restartRequired"] is True
    assert result["restart"]["awaitingConfirmation"] is True
    assert result["restart"]["attempted"] is False
    assert "no agent turn is open" in result["restart"]["reason"]
    assert not any(event.startswith("shutdown") for event in events)
    pending = json.loads(_pending(tmp_path).read_text(encoding="utf-8"))
    offered = channel_wheel("0.4.0.dev2")
    assert pending["track"] == "nightly"
    assert pending["version"] == "0.4.0.dev2"
    assert pending["wheel"] == offered.name
    assert pending["sha256"] == offered.sha256
    assert pending["resolved"]["resolvedVersion"] == "0.4.0.dev2"
    assert pending["before"] == {
        "pid": 4101,
        "epoch": "old",
        "version": "0.4.0.dev1",
    }


@pytest.mark.parametrize("scheduled", [False, True])
def test_missing_manager_installs_but_never_reports_restart_complete(monkeypatch, tmp_path, scheduled):
    from mobe.cli.commands.daemon import service

    events = _fake_upgrade(monkeypatch, tmp_path)
    def missing_manager(*args, **kwargs):
        raise _cli_get_services().CliError(
            "SERVICE_SUPERVISION_LOST", "systemctl unavailable",
            {"restart": {"reason": "manager-command-unavailable"}},
        )
    monkeypatch.setattr(service, "restart_supervised_daemon", missing_manager)
    argv = ["daemon", "upgrade"]
    if scheduled:
        _cli_get_services()._perform_upgrade(force=False, restart=False, awaiting_confirmation=True)
        argv.append("apply")
    result = CliRunner().invoke(_cli_root_app, [*argv, "--json"])
    assert result.exit_code == 1, result.output
    error = json.loads(result.stdout)
    assert error["code"] == "UPGRADE_RESTART_FAILED"
    data = error["data"]
    assert data["wheelInstalled"] is True and data["upgraded"] is False
    assert data["restartRequired"] is True and data["restartHint"] == "mobe daemon restart"
    assert data["upgradeCompleted"] is False and data["restart"]["restarted"] is False
    assert not any(e.startswith("shutdown") for e in events)
    assert json.loads(_pending(tmp_path).read_text())["before"]["pid"] == 4101


def test_restart_with_nothing_pending_does_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events = _fake_upgrade(monkeypatch, tmp_path)

    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "apply", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["restarted"] is False
    assert payload["reason"] == "no pending restart"
    assert events == []


def test_restart_applies_the_pending_restart_and_clears_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events = _fake_upgrade(monkeypatch, tmp_path)
    _cli_get_services()._perform_upgrade(force=False, restart=False, awaiting_confirmation=True)
    assert _pending(tmp_path).exists()

    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "apply", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["confirmedRestart"] is True
    assert payload["restart"]["restarted"] is True
    assert payload["restart"]["before"] == {
        "pid": 4101,
        "epoch": "old",
        "version": "0.4.0.dev1",
    }
    assert "upgradeSteps" in payload
    assert any(event.startswith("shutdown") for event in events)
    assert not _pending(tmp_path).exists()


def test_autoupdate_status_drops_stale_wait_after_confirmed_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_upgrade(monkeypatch, tmp_path)
    _cli_get_services()._perform_upgrade(force=False, restart=False, awaiting_confirmation=True)
    write_last_run(
        tmp_path / "state",
        {
            "ok": True,
            "wheelInstalled": True,
            "upgraded": False,
            "restartRequired": True,
            "restart": {
                "awaitingConfirmation": True,
                "reason": "restart waits for confirmation",
            },
        },
    )

    restarted = CliRunner().invoke(
        _cli_root_app, ["daemon", "upgrade", "apply", "--json"]
    )

    assert restarted.exit_code == 0, restarted.output
    record = read_last_run(tmp_path / "state")
    assert record is not None
    assert record["upgraded"] is True
    assert record["restartRequired"] is False
    assert record["restart"]["awaitingConfirmation"] is False
    assert record["restartConfirmation"]["via"] == "mobe daemon upgrade apply"
    assert "waits for confirmation" not in json.dumps(record)

    monkeypatch.setattr(
        _cli_support,
        "_daemon_request",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            ipc_errors.DaemonUnavailableError("status probe unavailable")
        ),
    )
    status = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "status", "--json"])
    assert status.exit_code == 0, status.output
    last_run = json.loads(status.stdout)["lastRun"]
    assert last_run["restartRequired"] is False
    assert last_run["restartConfirmation"]["newPid"] == 4202
    assert "waits for confirmation" not in json.dumps(last_run)


_BETWEEN = {"running": True, "pid": 4303, "epoch": "between", "version": "0.4.0.dev2"}


def _install_with_recorded_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, before: dict[str, object], *, ping: dict[str, object] | None = None
) -> list[str]:
    """Install dev2 by the timer, then record ``before`` as the daemon it found.

    ``ping`` (when given) is what the running daemon answers until shutdown.
    """

    events = _fake_upgrade(monkeypatch, tmp_path)
    _cli_get_services()._perform_upgrade(force=False, restart=False, awaiting_confirmation=True)
    pending = json.loads(_pending(tmp_path).read_text(encoding="utf-8"))
    pending["before"] = before
    _pending(tmp_path).write_text(json.dumps(pending), encoding="utf-8")
    if ping is not None:
        fake_request = _cli_support._daemon_request

        def request(method: str, params: object = None, **kwargs: object) -> object:
            if method == "ping" and not any(e.startswith("shutdown:") for e in events):
                events.append(f"ping:{kwargs.get('timeout', 15.0):g}")
                return dict(ping, phase="reconciled")
            return fake_request(method, params, **kwargs)

        monkeypatch.setattr(_cli_support, "_daemon_request", request)
    return events


def test_apply_confirms_a_new_generation_already_on_the_installed_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A daemon of another generation reporting the target version runs it."""

    events = _install_with_recorded_before(
        monkeypatch, tmp_path, {"pid": 9999, "epoch": "gone", "version": "0.4.0.dev1"}, ping=_BETWEEN
    )

    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "apply", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["restarted"] is False
    assert payload["reason"] == "daemon was already restarted after the install"
    assert not any(event.startswith("shutdown") for event in events)
    assert not _pending(tmp_path).exists()
    record = read_last_run(tmp_path / "state")
    assert record is not None
    assert record["restart"]["after"] == {"pid": 4303, "epoch": "between", "version": "0.4.0.dev2"}
    assert record["restartConfirmation"]["newPid"] == 4303


def test_apply_restarts_a_new_pid_that_still_runs_the_old_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A new pid alone is not the installed code: the fake daemon answers dev1."""

    events = _install_with_recorded_before(
        monkeypatch, tmp_path, {"pid": 9999, "epoch": "gone", "version": "0.4.0.dev1"}
    )

    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "apply", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["restart"]["restarted"] is True
    assert payload["restart"]["before"] == {"pid": 4101, "epoch": "old", "version": "0.4.0.dev1"}
    assert payload["restart"]["after"]["version"] == "0.4.0.dev2"
    assert any(event.startswith("shutdown") for event in events)
    assert not _pending(tmp_path).exists()


def test_apply_restarts_a_new_pid_without_epoch_on_the_old_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A record without epoch: a different pid still needs the target version."""

    events = _install_with_recorded_before(
        monkeypatch, tmp_path, {"pid": 9999, "version": "0.4.0.dev1"}
    )

    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "apply", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["restart"]["restarted"] is True
    assert payload["restart"]["before"]["pid"] == 4101
    assert any(event.startswith("shutdown") for event in events)
    assert not _pending(tmp_path).exists()


def test_apply_keeps_a_pending_record_rewritten_during_the_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Clearing compares the record apply read; a newer install's record stays."""

    from mobe.cli.commands.upgrade import autoupdate

    _install_with_recorded_before(
        monkeypatch, tmp_path, {"pid": 9999, "epoch": "gone", "version": "0.4.0.dev1"}
    )
    newer = {"track": "nightly", "version": "0.4.0.dev3", "before": {"pid": 4202, "epoch": "new"}}
    restart = autoupdate._restart_daemon_onto_install

    def restart_then_reinstall(*args: object, **kwargs: object) -> object:
        result = restart(*args, **kwargs)
        _pending(tmp_path).write_text(json.dumps(newer), encoding="utf-8")
        return result

    monkeypatch.setattr(autoupdate, "_restart_daemon_onto_install", restart_then_reinstall)

    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "apply", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(_pending(tmp_path).read_text(encoding="utf-8")) == newer


def test_apply_keeps_the_pending_restart_when_the_daemon_hides_its_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events = _install_with_recorded_before(
        monkeypatch, tmp_path, {"pid": 9999, "epoch": "gone", "version": "0.4.0.dev1"},
        ping={"running": True, "pid": 4303, "epoch": "between"},
    )

    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "apply", "--json"])

    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["code"] == "INVALID_RESPONSE"
    assert not any(event.startswith("shutdown") for event in events)
    assert _pending(tmp_path).exists()


def test_apply_keeps_obligation_if_install_no_longer_matches_target(monkeypatch, tmp_path):
    events = _install_with_recorded_before(monkeypatch, tmp_path, {"pid": 4101, "epoch": "old"})
    path = _pending(tmp_path)
    pending = json.loads(path.read_text())
    pending["version"] = "0.4.0.dev3"
    path.write_text(json.dumps(pending))
    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "apply", "--json"])
    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["code"] == "UPGRADE_VERSION_MISMATCH"
    assert json.loads(path.read_text()) == pending
    assert not any(event.startswith("shutdown") for event in events)


def test_apply_calls_the_shared_upgrade_step_runner(monkeypatch, tmp_path) -> None:
    from mobe.cli.commands.upgrade import commands as upgrade_commands

    _fake_upgrade(monkeypatch, tmp_path)
    calls: list[str] = []
    monkeypatch.setattr(
        upgrade_commands,
        "_run_upgrade_steps",
        lambda services: calls.append("run") or {"steps": [], "pending": []},
    )
    _cli_get_services()._perform_upgrade(force=False, restart=False, awaiting_confirmation=True)

    result = CliRunner().invoke(_cli_root_app, ["daemon", "upgrade", "apply", "--json"])

    assert result.exit_code == 0, result.output
    assert calls == ["run"]
