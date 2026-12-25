import json
import subprocess

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common.root import app
from mobe.cli.commands.common.services import get_services as _cli_get_services
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)
from mobe.core.app.lifecycle.health import database
from mobe.kernel import ipc_errors
from tests.shell.cli.installation.test_cli_init import _isolate, _LiveProcess


def test_init_does_not_claim_readiness_when_database_probe_failed(monkeypatch):
    monkeypatch.setattr(_cli_get_services(), "_daemon_probe", lambda **kwargs: {
        "running": True, "storageHealth": {"healthy": False, "checkedAtMs": 123},
    })
    with pytest.raises(_cli_get_services().CliError, match="database health check failed$"):
        _cli_get_services()._wait_for_daemon(timeout=1)


class _RunningProcess(_LiveProcess):
    returncode = None


def _init_with_health(monkeypatch, tmp_path, health):
    """``mobe init --json`` with a started daemon that answers with this health report."""
    _isolate(monkeypatch, tmp_path)
    started = []

    def spawn(argv, **kwargs):
        started.append(_RunningProcess(argv, **kwargs))
        return started[-1]

    def probe(**_kwargs):
        if not started:
            raise ipc_errors.DaemonUnavailableError("not started")
        return {"running": True, "storageHealth": health.status()}

    services = _cli_get_services()
    monkeypatch.setattr(subprocess, "Popen", spawn)
    monkeypatch.setattr(services, "_daemon_probe", probe)
    monkeypatch.setattr(services, "_daemon_ready_for_process", lambda *_args, **_kwargs: True)
    result = CliRunner().invoke(app, ["init", "--no-service", "--ready-timeout", "5", "--json"])
    assert started, result.output
    assert result.exit_code == 1, result.output
    return json.loads(result.stdout)


def _health(tmp_path):
    root = tmp_path / "databases"
    root.mkdir()
    return database.DatabaseHealth(root, epoch="test", databases=("inbox.sqlite3",), log=lambda *_a, **_k: None)


def test_init_names_the_database_and_the_sqlite_error(monkeypatch, tmp_path):
    health = _health(tmp_path)
    health.check()

    payload = _init_with_health(monkeypatch, tmp_path, health)

    assert payload["code"] == "DAEMON_START_FAILED"
    assert payload["error"] == (
        "daemon is reachable but its database health check failed (inbox.sqlite3: SQLITE_CANTOPEN)"
    )
    data = payload["data"]
    assert data["errorType"] == "databaseHealth"
    assert data["child"]["alive"] is True
    assert set(data["storageHealth"]) == {"failures", "heartbeatError", "checkedAtMs", "durationMs"}
    assert data["storageHealth"]["failures"] == [{
        "database": "inbox.sqlite3", "errorType": "OperationalError",
        "sqliteErrorCode": 14, "sqliteErrorName": "SQLITE_CANTOPEN", "errno": None,
    }]


def test_init_says_when_only_the_health_file_could_not_be_written(monkeypatch, tmp_path):
    health = _health(tmp_path)
    (tmp_path / "databases" / "inbox.sqlite3").touch()

    def refuse(*_args):
        raise PermissionError("injected")

    monkeypatch.setattr(database, "atomic_json_write", refuse)
    health.check()

    payload = _init_with_health(monkeypatch, tmp_path, health)

    assert payload["error"].endswith("(daemon-health.json could not be written: PermissionError)")
    assert payload["data"]["storageHealth"]["failures"] == []
    assert payload["data"]["storageHealth"]["heartbeatError"] == "PermissionError"


def test_legacy_probe_without_health_keeps_compatibility(monkeypatch):
    monkeypatch.setattr(_cli_get_services(), "_daemon_probe", lambda **kwargs: {"running": True})
    assert _cli_get_services()._wait_for_daemon(timeout=1)["running"]
