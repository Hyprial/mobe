"""Inventory and assertion contract for #3114. Unknown is never a pass.

One file may implement multiple IDs. The runner passes the selected IDs explicitly.
A result must belong to this invocation, commit and package set and must name every
required assertion. Product scripts never supply executable shell fragments.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "contract/e2e/product-cases.json"
SIZES = {3175: 13, 3176: 38, 3177: 28, 3178: 34, 3179: 31, 3180: 25, 3181: 33, 3182: 37}
PATHS = re.compile(
    r"(?:contract/e2e/product/[a-z0-9_/-]+\.py|gui/tests/acceptance/product/[a-z0-9_/-]+\.mjs)"
)
DEFAULT_CHECKS = ("action", "outcome", "recovery")


def unique(pairs: list[tuple]) -> dict:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate JSON key")
    return values


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@dataclass(frozen=True)
class Case:
    issue: int
    code: str
    name: str
    test: str | None
    checks: tuple[str, ...]


def registered(path: str | None, root: Path = ROOT) -> bool:
    if path is None:
        return False
    if not isinstance(path, str) or not PATHS.fullmatch(path) or "//" in path:
        raise ValueError("test must be a product Python or browser file")
    target = root / path
    if target.resolve() != target or not target.is_file():
        raise ValueError(f"missing or indirect product test: {path}")
    return True


def load(suite: str, path: Path = SOURCE) -> list[Case]:
    doc = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if doc["schema"] != "mobe-product-cases/v1" or doc["version"] != "0.5.7":
        raise ValueError("unexpected product inventory")
    sizes = {}
    cases = {}

    def add(issue: int, row: dict) -> None:
        code = row["id"]
        if code in cases or not re.fullmatch(r"team|G\d{2}|F\d{2}\.\d{2}", code):
            raise ValueError("duplicate or invalid product ID")
        if (code == "team") != (issue == 3114) or set(row) - {
            "name",
            "id",
            "test",
            "also",
        }:
            raise ValueError("invalid product row")
        checks = (*DEFAULT_CHECKS, *row.get("also", []))
        if len(set(checks)) != len(checks) or any(
            not re.fullmatch(r"[a-z0-9.-]+", x) for x in checks
        ):
            raise ValueError("invalid assertion list")
        registered(row["test"])
        cases[code] = Case(issue, code, row["name"], row["test"], checks)

    for group in doc["groups"]:
        issue = group["issue"]
        if issue in sizes:
            raise ValueError("duplicate issue")
        sizes[issue] = 0
        for section in group["sections"]:
            for row in section["cases"]:
                add(issue, row)
                sizes[issue] += 1
    add(3114, doc["collaboration"])
    if sizes != SIZES or suite not in {"all", *map(str, SIZES)}:
        raise ValueError("unknown module or incomplete product inventory")
    return [c for c in cases.values() if suite == "all" or str(c.issue) == suite]
