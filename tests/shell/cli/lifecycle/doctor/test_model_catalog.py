"""The doctor command presents daemon-owned logical model diagnostics."""

import pytest

from mobe.cli.commands.common import support
from mobe.cli.commands.doctor import commands
from mobe.cli.runtime import entry as _entry  # noqa: F401


@pytest.mark.parametrize(("catalog", "reason", "status"), [
    ("available", "available", "ok"),
    ("available", "unbound", "warn"),
    ("available", "model-not-found", "fail"),
    ("unavailable", "catalog-unavailable", "fail"),
])
def test_doctor_presents_daemon_model_report(monkeypatch, tmp_path, catalog, reason, status):
    monkeypatch.setenv("MOBE_HOME", str(tmp_path))
    backup = tmp_path / "agents/worker/state/credential-backups/codex/auth.json"
    backup.parent.mkdir(parents=True)
    backup.write_bytes(b"fixture")
    observed = []
    member = {"agentId": "a.example", "member": "worker", "reason": reason}
    report = {"catalog": catalog, "members": [member]}

    def request(method, params=None, **kwargs):
        if method == "doctor.model-catalog":
            observed.append(params)
            return report
        if method == "ps":
            return {"daemon": {"running": True}}
        return {"agents": [], "adapters": []}

    monkeypatch.setattr(support, "_daemon_request", request)
    checks = {row["name"]: row for row in commands._doctor_result()["checks"]}
    assert observed == [{}]
    assert checks["model-catalog"]["status"] == status
    assert checks["model-catalog"]["metrics"] == report
    assert "codex-credential-backups" not in checks
