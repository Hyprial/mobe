"""``mobe doctor`` compares the CLI's version with the daemon's (#1584).

A CLI that is another build than the daemon it talks to can lack flags the
daemon expects or read its answers differently. Doctor reports the mismatch as
a warning with the way forward and never fails on it: an upgrade in progress
is a legitimate moment of skew.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)
from mobe import __version__
from tests.shell.cli.lifecycle.doctor.doctor_support import checks as _checks, doctor as _doctor


def _ps(version: object) -> dict[str, object]:
    return {"daemon": {"running": True, "version": version}, "zenoh": None}


def test_matching_versions_are_ok(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setenv("MOBE_HOME", str(tmp_path))
    check = _checks(_doctor(monkeypatch, _ps(__version__)))["cli-daemon-version"]
    assert check["status"] == "ok"
    assert __version__ in check["detail"]


def test_a_different_daemon_build_only_warns(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setenv("MOBE_HOME", str(tmp_path))
    result = _doctor(monkeypatch, _ps("0.0.1-other"))
    check = _checks(result)["cli-daemon-version"]
    assert check["status"] == "warn"
    assert __version__ in check["detail"] and "0.0.1-other" in check["detail"]
    assert check["action"]["command"] == "mobe daemon restart"


def test_a_daemon_without_a_version_is_not_judged(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setenv("MOBE_HOME", str(tmp_path))
    assert "cli-daemon-version" not in _checks(_doctor(monkeypatch, _ps(None)))
