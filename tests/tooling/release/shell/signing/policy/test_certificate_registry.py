"""The signing certificate registry and its expiry and fingerprint checks (P1, design section 4.6).

The registry is public data: environment, kind, public SHA-256 and notAfter.
Every test passes an explicit clock; none compares the real registry with the
wall clock, so the suite does not change verdict as the dates approach.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
from pathlib import Path

import pytest

from tests.tooling.release.shell.support import ROOT

SCRIPT = ROOT / "scripts" / "ci" / "check_signing_cert_expiry.py"
_spec = importlib.util.spec_from_file_location("check_signing_cert_expiry", SCRIPT)
checker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(checker)

AUTO_DEVELOPER_ID = "25390F780985ACED35554A4A941BE204C112F042841B7A84DD21FEF9A073C9E7"
AUTO_DISTRIBUTION = "3E62203141FFBAA54AFB6C58DCA51FB8834A4AEA62CBB064DA13F30FE0982A83"


def _at(text: str) -> dt.datetime:
    return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def _row(environment: str = "macos-auto-signing", kind: str = "developer-id-application", sha256: str | None = AUTO_DEVELOPER_ID,
         not_after: str = "2028-01-19T10:51:00Z", **extra: str) -> dict:
    return {"environment": environment, "kind": kind, "sha256": sha256, "notAfter": not_after, **extra}


def _write(tmp_path: Path, rows: list[dict]) -> Path:
    path = tmp_path / "registry.json"
    path.write_text(json.dumps({"schemaVersion": 1, "certificates": rows}), encoding="utf-8")
    return path


def test_the_registry_covers_every_signing_environment_with_the_measured_auto_track_certificates() -> None:
    rows = checker.load()
    groups = {(row["environment"], row["kind"]) for row in rows}
    assert groups == {
        ("macos-auto-signing", "developer-id-application"),
        ("ios-auto-upload", "apple-distribution"),
        ("release-signing", "developer-id-application"),
        ("release-signing", "apple-distribution"),
    }
    by_group = {(row["environment"], row["kind"]): row for row in rows}
    assert by_group[("macos-auto-signing", "developer-id-application")]["sha256"] == AUTO_DEVELOPER_ID
    assert by_group[("ios-auto-upload", "apple-distribution")]["sha256"] == AUTO_DISTRIBUTION
    assert all(row["sha256"] is None and row["todo"] for row in rows if row["environment"] == "release-signing")


@pytest.mark.parametrize("mutate, message", [
    (lambda row: row.update(environment="staging"), "unknown environment"),
    (lambda row: row.update(sha256="25:39"), "64 upper-case hex"),
    (lambda row: row.update(notAfter="2028-01-19"), "YYYY-MM-DDTHH:MM:SSZ"),
    (lambda row: row.update(sha256=None), "must say why in todo"),
    (lambda row: row.update(password="x"), "exactly environment"),
])
def test_a_malformed_row_is_refused(tmp_path: Path, mutate, message: str) -> None:
    row = _row()
    mutate(row)
    with pytest.raises(checker.RegistryError, match=message):
        checker.load(_write(tmp_path, [row]))


def test_expiry_is_quiet_early_warns_within_sixty_days_and_fails_only_when_asked() -> None:
    rows = [_row()]
    code, lines = checker.expiry(rows, _at("2027-06-01T00:00:00Z"))
    assert code == 0 and not any(line.startswith("::") for line in lines)
    code, lines = checker.expiry(rows, _at("2027-12-01T00:00:00Z"), fail_on_expired=True)
    assert code == 0 and lines[0].startswith("::warning title=Signing certificate expiry::")
    code, lines = checker.expiry(rows, _at("2028-01-20T00:00:00Z"))
    assert code == 0 and lines[0].startswith("::warning title=Signing certificate expired::")
    code, lines = checker.expiry(rows, _at("2028-01-20T00:00:00Z"), fail_on_expired=True)
    assert code == 1 and lines[0].startswith("::error title=Signing certificate expired::")


def test_expiry_judges_a_group_by_its_newest_certificate_during_a_renewal() -> None:
    rows = [_row(sha256="A" * 64, not_after="2027-01-01T00:00:00Z"), _row()]
    code, lines = checker.expiry(rows, _at("2027-06-01T00:00:00Z"), fail_on_expired=True)
    assert code == 0 and not any(line.startswith("::") for line in lines)


def test_expiry_for_one_environment_ignores_the_others_and_refuses_an_unregistered_one() -> None:
    rows = [_row(), _row(environment="release-signing", sha256=None, not_after="2027-01-01T00:00:00Z", todo="later")]
    code, _ = checker.expiry(rows, _at("2027-06-01T00:00:00Z"), environments={"macos-auto-signing"}, fail_on_expired=True)
    assert code == 0
    code, _ = checker.expiry(rows, _at("2027-06-01T00:00:00Z"), environments={"release-signing"}, fail_on_expired=True)
    assert code == 1
    code, lines = checker.expiry(rows, _at("2027-06-01T00:00:00Z"), environments={"ios-auto-upload"}, fail_on_expired=True)
    assert code == 1 and "no certificate registered" in lines[0]


def test_a_fingerprint_must_match_a_registered_value() -> None:
    rows = [_row()]
    colons = ":".join(AUTO_DEVELOPER_ID[i:i + 2] for i in range(0, 64, 2)).lower()
    assert checker.fingerprint(rows, "macos-auto-signing", "developer-id-application", colons)[0] == 0
    code, lines = checker.fingerprint(rows, "macos-auto-signing", "developer-id-application", "B" * 64)
    assert code == 1 and lines[0].startswith("::error")
    assert checker.fingerprint(rows, "macos-auto-signing", "apple-distribution", AUTO_DEVELOPER_ID)[0] == 1
    assert checker.fingerprint(rows, "macos-auto-signing", "developer-id-application", "not-hex")[0] == 1


def test_an_unregistered_fingerprint_only_warns_and_prints_the_public_value() -> None:
    rows = [_row(environment="release-signing", sha256=None, todo="fill in from the next stable run")]
    code, lines = checker.fingerprint(rows, "release-signing", "developer-id-application", "C" * 64)
    assert code == 0 and lines[0].startswith("::warning") and "C" * 64 in lines[0]


def test_the_command_line_reports_a_broken_registry_and_runs_both_checks(tmp_path: Path, capsys) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    assert checker.main(["--registry", str(broken), "expiry"]) == 2
    registry = _write(tmp_path, [_row()])
    assert checker.main(["--registry", str(registry), "expiry", "--now", "2028-02-01T00:00:00Z"]) == 0
    assert checker.main(["--registry", str(registry), "expiry", "--now", "2028-02-01T00:00:00Z", "--fail-on-expired",
                         "--environment", "macos-auto-signing"]) == 1
    assert checker.main(["--registry", str(registry), "fingerprint", "--environment", "macos-auto-signing",
                         "--kind", "developer-id-application", "--sha256", AUTO_DEVELOPER_ID]) == 0
    assert "is registered" in capsys.readouterr().out
