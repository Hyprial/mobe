"""What a failed or drifted service tells the user to do next."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import mobe.cli.commands.daemon.service as service_module
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)
from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.daemon.unit_observation import service_status_render
from mobe.core.app.operations.service import LAUNCHD_LABEL, ServiceCommandError

from ..test_daemon_service_cli import status

INSTALL = "mobe daemon service install --yes"


@pytest.fixture
def background(tmp_path: Path) -> Path:
    unit = tmp_path / f"{LAUNCHD_LABEL}.plist"
    unit.write_text(
        '<?xml version="1.0"?><plist version="1.0"><dict>'
        "<key>ProcessType</key><string>Background</string></dict></plist>",
        encoding="utf-8",
    )
    return unit


def _raise(error: BaseException):
    def call(*_args: object, **_kwargs: object):
        raise error

    return call


@pytest.mark.parametrize(
    ("running", "serving", "expected"),
    [
        (False, None, "could not confirm that the daemon is running"),
        (False, 4202, "the daemon is still running"),
        (True, None, "the daemon is still running"),
    ],
)
def test_install_failure_reports_only_an_observed_daemon(
    monkeypatch: pytest.MonkeyPatch, running: bool, serving: int | None, expected: str
) -> None:
    manager = SimpleNamespace(
        capture_unit_state=lambda: (None, False),
        install=_raise(ServiceCommandError("bootstrap refused", reason="manager-command-failed")),
        status=lambda: status(running=running),
    )
    monkeypatch.setattr(service_module, "_serving_daemon_pid", lambda: serving)
    with pytest.raises(get_services().CliError) as caught:
        service_module._install_status(manager)
    assert expected in str(caught.value)
    assert "not running" not in str(caught.value)
    assert str(caught.value).count(INSTALL) == 1


def test_missing_launchctl_still_names_the_recovery_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = _raise(
        ServiceCommandError("launchctl not found", reason="manager-command-unavailable")
    )
    manager = SimpleNamespace(capture_unit_state=missing, status=missing)
    monkeypatch.setattr(service_module, "_serving_daemon_pid", lambda: None)
    with pytest.raises(get_services().CliError) as caught:
        service_module._install_status(manager)
    assert "launchctl not found" in str(caught.value)
    assert str(caught.value).count(INSTALL) == 1


@pytest.mark.parametrize(
    "error",
    [
        ServiceCommandError("bootstrap timed out", reason="manager-command-timeout"),
        ServiceCommandError("run it elsewhere", reason="service-install-from-daemon"),
        PermissionError("read-only directory"),
    ],
)
def test_a_failed_repair_says_to_run_the_repair_again(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    monkeypatch.setattr(
        service_module, "_service_manager", lambda: SimpleNamespace(reconcile=_raise(error))
    )
    check = service_module.daemon_service_doctor_check(serving_pid=4202, fix=True)
    assert check is not None and check["status"] == "fail"
    assert check["action"]["command"] == "mobe doctor --fix"
    assert "`mobe doctor --fix`" in check["action"]["description"]


def test_a_failed_inspection_does_not_suggest_an_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = ServiceCommandError("print failed", reason="manager-command-failed")
    monkeypatch.setattr(
        service_module, "_service_manager", lambda: SimpleNamespace(inspect=_raise(error))
    )
    check = service_module.daemon_service_doctor_check(serving_pid=4202, fix=False)
    assert check is not None
    assert check["action"]["command"] == "mobe daemon service status --json"


def test_doctor_names_the_install_for_a_supervised_background_service(
    monkeypatch: pytest.MonkeyPatch, background: Path
) -> None:
    manager = SimpleNamespace(
        unit_path=background,
        inspect=lambda serving_pid=None: status(unit_path=background, template_matches=False),
    )
    monkeypatch.setattr(service_module, "_service_manager", lambda: manager)
    check = service_module.daemon_service_doctor_check(serving_pid=4202, fix=False)
    assert check is not None and check["action"]["command"] == INSTALL
    assert "restart briefly" in check["action"]["description"]


def test_status_gives_no_advice_without_the_old_priority(tmp_path: Path) -> None:
    rendered = service_status_render(
        {"platform": "launchd", "attributed": True, "supervision": "lost",
         "unitPath": str(tmp_path / "missing.plist")}
    )
    assert "next:" not in rendered
