"""Check the product runner selects one isolated script for each set of cases."""

import importlib.util
import json
from pathlib import Path
import runpy
import sys
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize(("name", "codes"), [
    ("receipts", ("G10", "G24")),
    ("departure", ("G26", "G27", "G28")),
    ("offline", ("G29", "G30", "G31", "G32")),
    ("rejoin", ("G33",)),
])
def test_registered_suite(monkeypatch, name, codes):
    root = Path(__file__).resolve().parents[4] / "contract/e2e"
    inventory = json.loads((root / "product-cases.json").read_text(encoding="utf8"))
    group = next(row for row in inventory["groups"] if row["issue"] == 3177)
    entries = {case["id"]: case["test"] for section in group["sections"] for case in section["cases"]}
    filename = f"group_{name}.py"
    assert sorted(key for key, value in entries.items() if value == f"contract/e2e/product/{filename}") == list(codes)
    monkeypatch.syspath_prepend(str(root))
    spec = importlib.util.spec_from_file_location("group_members", root / "product/group_members.py")
    adapter = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "group_members", adapter)
    spec.loader.exec_module(adapter)
    launch = Mock()
    monkeypatch.setattr(adapter, "run_suite", launch)
    script = runpy.run_path(str(root / "product" / filename), run_name="__main__")
    launch.assert_called_once_with(script["run_cases"])
