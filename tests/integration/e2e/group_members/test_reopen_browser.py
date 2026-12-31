"""Verify the group scripts isolate unrelated cases and preserve blocked evidence."""

import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def adapter(monkeypatch):
    root = Path(__file__).resolve().parents[4] / "contract/e2e"
    monkeypatch.syspath_prepend(str(root))
    spec = importlib.util.spec_from_file_location("group_suite", root / "product/group_members.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("status", ["PASS", "FAIL", "BLOCKED"])
def test_new_reopen_window_cannot_prove_a_notification_was_suppressed(adapter, monkeypatch, status):
    monkeypatch.setattr(adapter, "check_reopen_window", lambda *args, **kwargs: status)
    results = {"F29.02": {"outcome": "BLOCKED"}}
    group = Mock(nodes=["owner", "member"], key="group", org="org")
    adapter.verify_reopened_window("root", group, "remove", ["1", "2", "3", "4"], results)
    assert results["F29.02"]["outcome"] == ("FAIL" if status == "FAIL" else "BLOCKED")


@pytest.mark.parametrize(("window", "expected"), [
    ("PASS", "PASS"), ("FAIL", "FAIL"), ("BLOCKED", "BLOCKED"),
])
def test_reopen_requires_both_new_windows(adapter, monkeypatch, window, expected):
    group = Mock(nodes=["owner", "member"], key="group", org="org")
    monkeypatch.setattr(adapter, "check_departure", lambda data, kind: (group, ["1", "2", "3", "4"]))
    monkeypatch.setattr(adapter, "check_reopen", Mock())
    monkeypatch.setattr(adapter, "check_rejoin", Mock())
    monkeypatch.setattr(adapter, "check_reopen_window", Mock(side_effect=["PASS", window]))
    results = {"F29.02": dict.fromkeys(("action", "reopen", "remove", "leave", "outcome"), "BLOCKED")}
    assert adapter.check_history("root", None, results) == [group, group]
    report = results["F29.02"]
    assert report["leave"] == report["remove"] == "PASS"
    assert report["reopen"] == expected
    assert report["outcome"] == ("FAIL" if window == "FAIL" else "BLOCKED")
