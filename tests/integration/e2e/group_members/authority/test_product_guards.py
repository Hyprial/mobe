"""Exercise G09 and G23 through the isolated product entry points."""

import importlib.util
import json
from pathlib import Path
import runpy
import sys
from unittest.mock import Mock

import pytest


@pytest.fixture
def adapter(monkeypatch):
    root = Path(__file__).resolve().parents[5] / "contract/e2e"
    monkeypatch.syspath_prepend(str(root))
    spec = importlib.util.spec_from_file_location("group_suite", root / "product/group_members.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_isolated_suite_keeps_incomplete_checks_blocked(adapter, tmp_path, monkeypatch):
    job = {"token": "unit", "sha": "test", "batch": "private", "cases": {"G23": ["action", "outcome", "recovery"]}}
    path = tmp_path / "result.json"
    monkeypatch.setenv("MOBE_PRODUCT_REQUEST", json.dumps(job))
    monkeypatch.setenv("MOBE_PRODUCT_RESULTS", str(path))
    monkeypatch.setattr(adapter, "short_temp_root", lambda: tmp_path)
    monkeypatch.setattr(adapter, "provision", lambda root, stack: "isolated")
    monkeypatch.setattr(adapter, "exercise", Mock(side_effect=AssertionError("unrelated scenario")))
    paths = []

    def verify(root, data, results):
        assert root.parent == tmp_path and root.is_dir() and data == "isolated"
        paths.append(root)
        assert results == {"G23": dict.fromkeys(job["cases"]["G23"], "BLOCKED")}
        results["G23"]["outcome"] = "PASS"

    adapter.run_suite(verify)
    assert len(paths) == 1 and not paths[0].exists()
    assert json.loads(path.read_text(encoding="utf8")) == {
        "token": "unit", "sha": "test", "batch": "private",
        "results": {"G23": {"action": "BLOCKED", "outcome": "PASS", "recovery": "BLOCKED"}},
    }


@pytest.mark.parametrize("passed", [False, True])
def test_outsider_failure_cannot_be_overwritten_by_the_ordinary_denial(adapter, monkeypatch, passed):
    results = {"G09": {"action": "BLOCKED", "outcome": "BLOCKED", "recovery": "BLOCKED"}}
    group = Mock()
    monkeypatch.setattr(adapter, "Group", lambda *_: group)
    monkeypatch.setattr(adapter, "create_group", lambda *_: "id")
    outsider = Mock(side_effect=None if passed else AssertionError("accepted outsider"))
    monkeypatch.setattr(adapter, "check_outsider", outsider)
    group.actors = ["owner", "member"]
    adapter.check_membership(None, results, "user:outsider")
    outsider.assert_called_once_with(group, "user:outsider")
    assert results["G09"]["outcome"] == ("PASS" if passed else "FAIL")
    assert results["G09"]["recovery"] == "BLOCKED"


def test_only_authority_script_runs_for_g23(adapter, monkeypatch):
    product = Path(adapter.__file__).parent
    inventory = json.loads((product.parent / "product-cases.json").read_text(encoding="utf8"))
    group = next(row for row in inventory["groups"] if row["issue"] == 3177)
    cases = {row["id"]: row["test"] for section in group["sections"] for row in section["cases"]}
    assert cases["G09"] == "contract/e2e/product/group_members.py"
    assert cases["G23"] == "contract/e2e/product/group_authority.py"
    launch = Mock()
    monkeypatch.setitem(sys.modules, "group_members", adapter)
    monkeypatch.setattr(adapter, "run_suite", launch)
    script = runpy.run_path(str(product / "group_authority.py"), run_name="__main__")
    launch.assert_called_once_with(script["run_cases"])


@pytest.mark.parametrize(("evidence", "verdict"), [
    ({}, "PASS"), ({"gui": "BLOCKED"}, "BLOCKED"), ({"read": "BLOCKED"}, "BLOCKED"),
    ({"read": "FAIL", "gui": "BLOCKED"}, "FAIL"), ({"write": "FAIL"}, "FAIL"), ({"gui": "FAIL"}, "FAIL"),
])
def test_authority_recovery_requires_all_three_observations(adapter, monkeypatch, tmp_path, evidence, verdict):
    path = Path(adapter.__file__).with_name("group_authority.py")
    spec = importlib.util.spec_from_file_location("group_authority", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setitem(sys.modules, "group_members", adapter)
    ordinary = Mock()
    check = Mock(return_value={"read": "PASS", "write": "PASS", "gui": "PASS", **evidence})
    monkeypatch.setattr(adapter, "check_membership", ordinary)
    monkeypatch.setattr(script, "check_authority", check)
    results = {"G23": {"action": "FAIL", "outcome": "PASS", "recovery": "BLOCKED"}}
    script.run_cases(tmp_path, "isolated", results)
    ordinary.assert_called_once_with("isolated", results)
    check.assert_called_once_with(
        "isolated", adapter.Group, adapter.create_group, adapter.await_result, root=tmp_path, gui=True,
    )
    assert results["G23"] == {"action": "FAIL", "outcome": "PASS", "recovery": verdict}
