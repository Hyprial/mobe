"""When a contract change asks for a new number of one method."""

from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts/ci/check_method_compat.py"
_spec = importlib.util.spec_from_file_location("check_method_compat", SCRIPT)
assert _spec is not None and _spec.loader is not None
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

METHOD: dict[str, Any] = {
    "name": "note.set", "httpExposed": True,
    "paramsSchema": {"type": "object", "required": ["id"], "properties": {
        "id": {"type": "string"}, "kind": {"type": "string", "enum": ["a", "b"]}, "size": {"type": ["integer", "null"]}}},
    "resultSchema": {"type": "object", "required": ["ok", "rows"], "properties": {
        "ok": {"type": "boolean"}, "label": {"type": "string", "enum": ["x", "y"]},
        "rows": {"type": "array", "items": {"type": "object", "properties": {"at": {"type": "integer"}}}}}},
}


def _found(change) -> dict[str, list[str]]:
    after = copy.deepcopy(METHOD)
    change(after)
    return check.breaking({"x-mobe-methods": [METHOD]}, {"x-mobe-methods": [after]})


def _set(part: str, path: list[str], value: Any):
    def change(method: dict[str, Any]) -> None:
        node = method[part]
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value
    return change


def _drop(part: str, path: list[str]):
    def change(method: dict[str, Any]) -> None:
        node = method[part]
        for key in path[:-1]:
            node = node[key]
        del node[path[-1]]
    return change


@pytest.mark.parametrize("change", [
    pytest.param(_set("paramsSchema", ["required"], ["id", "kind"]), id="new required parameter"),
    pytest.param(_drop("paramsSchema", ["properties", "kind"]), id="parameter removed"),
    pytest.param(_set("paramsSchema", ["properties", "kind", "enum"], ["a"]), id="value no longer accepted"),
    pytest.param(_set("paramsSchema", ["properties", "size", "type"], "integer"), id="type no longer accepted"),
    pytest.param(_set("paramsSchema", ["properties", "id", "maxLength"], 8), id="new limit"),
    pytest.param(_drop("resultSchema", ["properties", "label"]), id="result field removed"),
    pytest.param(_set("resultSchema", ["required"], ["ok"]), id="result field not always there"),
    pytest.param(_set("resultSchema", ["properties", "ok", "type"], ["boolean", "null"]), id="result may be null"),
    pytest.param(_set("resultSchema", ["properties", "rows", "items", "properties", "at", "type"], "string"),
                 id="type inside a list"),
])
def test_a_change_that_breaks_an_installed_page_is_found(change) -> None:
    assert list(_found(change)) == ["note.set"]


@pytest.mark.parametrize("change", [
    pytest.param(lambda method: None, id="nothing"),
    pytest.param(lambda method: method.update(httpExposed=False), id="no longer exposed"),
    pytest.param(_set("paramsSchema", ["properties", "note"], {"type": "string"}), id="optional parameter"),
    pytest.param(_set("paramsSchema", ["required"], []), id="parameter became optional"),
    pytest.param(_set("paramsSchema", ["properties", "kind", "enum"], ["a", "b", "c"]), id="another value accepted"),
    pytest.param(_set("resultSchema", ["properties", "extra"], {"type": "string"}), id="new result field"),
    pytest.param(_set("resultSchema", ["properties", "label", "enum"], ["x"]), id="result narrower"),
    pytest.param(_set("resultSchema", ["properties", "ok", "description"], "text"), id="description"),
])
def test_a_change_that_an_installed_page_survives_asks_for_nothing(change) -> None:
    assert _found(change) == {}


def test_a_removed_method_needs_no_number() -> None:
    assert check.breaking({"x-mobe-methods": [METHOD]}, {"x-mobe-methods": []}) == {}


def test_only_the_changed_method_is_asked_for() -> None:
    found = {"note.set": ["x"]}
    assert check.refusals(None, {}, found) == []
    assert [item.split(":")[0] for item in check.refusals({}, {}, found)] == ["note.set"]
    assert "to 2" in check.refusals({}, {}, found)[0]
    assert "to 4" in check.refusals({"note.set": 3}, {"note.set": 3}, found)[0]
    assert check.refusals({"note.set": 3}, {"note.set": 4}, found) == []
    assert check.refusals({}, {"note.get": 2}, found)
    assert check.refusals({"gone": 2}, {}, {})


def test_the_script_reads_the_table_that_the_daemon_uses() -> None:
    from mobe.kernel.impl.contracts.daemon.page_access.compat import METHOD_COMPAT

    assert check.numbers((ROOT / check.COMPAT_FILE).read_text(encoding="utf-8")) == dict(METHOD_COMPAT)


@pytest.mark.parametrize("table", ["{'a': 1}", "{'a': '2'}", "[]"])
def test_a_table_it_cannot_read_is_an_error(table: str) -> None:
    with pytest.raises(ValueError):
        check.numbers(f"METHOD_COMPAT = MappingProxyType({table})")


def _git(home: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
        cwd=home, check=True, capture_output=True, text=True,
    ).stdout.strip()


def test_the_command_goes_red_then_green(tmp_path: Path) -> None:
    for name in ("scripts/ci/check_method_compat.py", "scripts/ci/check_daemon_contract_diff.py", check.COMPAT_FILE):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text((ROOT / name).read_text(encoding="utf-8"), encoding="utf-8")
    contract = tmp_path / "contract/daemon-request/openapi.json"
    contract.parent.mkdir(parents=True)
    contract.write_text(json.dumps({"x-mobe-methods": [METHOD]}), encoding="utf-8")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    base = _git(tmp_path, "rev-parse", "HEAD")

    def run() -> int:
        return subprocess.run(
            [sys.executable, "scripts/ci/check_method_compat.py", "--base-ref", base], cwd=tmp_path, capture_output=True,
        ).returncode

    assert run() == 0
    changed = copy.deepcopy(METHOD)
    changed["paramsSchema"]["required"].append("kind")
    contract.write_text(json.dumps({"x-mobe-methods": [changed]}), encoding="utf-8")
    assert run() == 1
    compat = tmp_path / check.COMPAT_FILE
    text = compat.read_text(encoding="utf-8")
    assert text.count("MappingProxyType({})") == 1
    compat.write_text(text.replace("MappingProxyType({})", 'MappingProxyType({"note.set": 2})'), encoding="utf-8")
    assert run() == 0
    assert subprocess.run(
        [sys.executable, "scripts/ci/check_method_compat.py", "--base-ref", "nope"], cwd=tmp_path, capture_output=True,
    ).returncode == 2
