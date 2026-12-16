"""A retired setup path cannot authorize hosting."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]


def test_reserved_setup_authority_is_absent() -> None:
    reserved = []
    for path in (ROOT / "src").rglob("*.py"):
        tree = ast.parse(path.read_text())
        relative = str(path.relative_to(ROOT / "src"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and "squire-container" in node.value:
                reserved.append((relative, node.value))
    assert reserved == []
