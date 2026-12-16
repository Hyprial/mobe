"""E2E org prerequisites use the supported org lifecycle, not bare spaces."""

from __future__ import annotations

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
E2E = ROOT / "contract" / "e2e"


def _literal_prefix(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr) and node.values:
        first = node.values[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return first.value
    return None


def _bare_group_space_creations(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or len(node.args) < 3:
            continue
        first = _literal_prefix(node.args[0])
        second = _literal_prefix(node.args[1])
        name = _literal_prefix(node.args[2])
        if first == "fs" and second == "create" and name and name.startswith("group-"):
            lines.append(node.lineno)
    return lines


def test_no_e2e_fixture_fabricates_an_org_as_a_bare_fs_space() -> None:
    offenders = {
        str(path.relative_to(ROOT)): lines
        for path in E2E.rglob("*.py")
        if (lines := _bare_group_space_creations(path))
    }
    assert offenders == {}


def test_direct_message_probes_do_not_provision_orgs() -> None:
    offenders = []
    for runner in (
        "run-agy-acp-lifecycle.py", "run-codex-worker.py", "run-resident-providers.py",
        "_two_machine/local.py", "run-hosted-start.py", "run-hosted-upgrade.py", "run-hosted-registry.py",
    ):
        tree = ast.parse((E2E / runner).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            method = getattr(node.func, "attr", None)
            prefix = [_literal_prefix(arg) for arg in node.args[:2]]
            if method in {"ensure_local_org", "ensure_org_space", "use_test_org_registry"} or prefix == ["org", "create"]:
                offenders.append((runner, node.lineno))
    assert offenders == []
