"""Inventory and assertion contract for #3114. Unknown is never a pass.

One file may implement multiple IDs. The runner passes the selected IDs explicitly.
A result must belong to this invocation, commit and package set and must name every
required assertion. Product scripts never supply executable shell fragments.

The scope fingerprint pins the reviewed module, ID and disposition in #3139
comment 8151393280. Adapter registrations can change without changing scope.
Paired operations in #3176, #3181 and #3182 need evidence from two independent
jobs in addition to their ordinary adapter. Mobile checks still require iOS.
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
PAIRED = frozenset({"F06.05", "F26.04", "F27.02", "F30.06", "F30.08"})
APPROVED_SCOPE = "526ffeac5dd7787f3dc2f0f47d4b6f22697ab7636214da401ea9bbb1dadcf6ba"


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
    scope: str = "full"
    pair_test: str | None = None


def approved_scope(cases: list[Case]) -> bool:
    rows = sorted(f"{c.issue}|{c.code}|{c.scope}" for c in cases)
    return hashlib.sha256("\n".join(rows).encode()).hexdigest() == APPROVED_SCOPE


def dispositions(group: dict) -> dict[str, str]:
    tiers = {}
    for tier in ("partial", "deferred"):
        if not isinstance(group.get(tier), list):
            raise ValueError("missing partial or deferred list")
        for code in group[tier]:
            if code in tiers:
                raise ValueError("duplicate scope decision")
            tiers[code] = tier
    return tiers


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
    if (
        doc["schema"] != "mobe-product-cases/v1"
        or doc["version"] != "0.5.7"
        or doc["requirements"] != 3114
        or doc["decisions"] != 3139
    ):
        raise ValueError("unexpected product inventory")
    sizes = {}
    cases = {}
    paired = doc.get("paired")
    if not isinstance(paired, dict) or set(paired) != PAIRED:
        raise ValueError("missing or unexpected paired operation")
    pair_paths = [path for path in paired.values() if registered(path)]
    if len(pair_paths) != len(set(pair_paths)):
        raise ValueError("each paired operation needs a separate adapter")

    def add(issue: int, row: dict, tier: str) -> None:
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
        if tier != "deferred":
            registered(row["test"])
        if row["test"] in pair_paths or code in paired and tier == "deferred":
            raise ValueError(
                "paired adapter overlaps an ordinary test or deferred case"
            )
        cases[code] = Case(
            issue, code, row["name"], row["test"], checks, tier, paired.get(code)
        )

    for group in doc["groups"]:
        issue = group["issue"]
        if issue in sizes:
            raise ValueError("duplicate issue")
        sizes[issue] = 0
        tiers = dispositions(group)
        for section in group["sections"]:
            for row in section["cases"]:
                add(issue, row, tiers.pop(row["id"], "full"))
                sizes[issue] += 1
        if tiers:
            raise ValueError("incomplete inventory or decision in wrong module")
    add(3114, doc["collaboration"], "team")
    if sizes != SIZES or suite not in {"all", *map(str, SIZES)}:
        raise ValueError("unknown module or incomplete product inventory")
    if not approved_scope(list(cases.values())):
        raise ValueError("release scope differs from #3139 (comment 8151393280)")
    for task in doc["daily"]:
        if "issue" in task and (task["ids"] or task["issue"] != 2103):
            raise ValueError("unexpected standalone daily issue")
        for code in task["ids"]:
            if code not in cases or cases[code].scope == "deferred":
                raise ValueError("daily checklist outside release scope")
    return [c for c in cases.values() if suite == "all" or str(c.issue) == suite]
