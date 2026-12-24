#!/usr/bin/env python3
# Rules, all by AST over src/mobe, outside ADAPTER:
# - R1 (blocks, no ledger): pycrdt is not imported, by statement or by a string argument of a call.
# - R2 (ledger): an OrgFS write_text states its document kind, `blocks` or `atomic_json`. Without one the
#   content is merged character by character, which can join two JSON values into a third one that
#   nobody wrote. Reviewed real text is listed in TEXT_WRITES by path, function and count.
# - R3 (ledger): an OrgFS write_text states `expect_version`, `base_version` or `create_only`.
# - INDIRECT (blocks, no ledger): write_text of an OrgFS receiver is called directly, not passed on or
#   fetched by getattr, because R2 and R3 cannot read the arguments of such a call.
# - R4 (reminder only): a whole-document read inside a loop, reported when it is new against the base.
#   It has false positives (retry loops) and misses reads behind a helper, so it never fails the run.
#
# An argument that repeats the default (False or None) states nothing. `**options` counts only when
# `options` is a dict literal assigned once in the same function; anything else states nothing.
# An OrgFS write is recognised by the receiver name (RECEIVERS), by three positional arguments, or by a
# keyword that only the OrgFS port has. pathlib's write_text matches none of these. Known gap: a receiver
# under another name whose arguments are all hidden in * or **.
#
# The ledger counts R2 and R3 per file, and stale rows fail. Against the PR base a rule's total never
# grows. A file may gain rows of a rule only when other files lost at least as many of that rule, so that
# moving code passes; each gain is printed. Known gap: fixing one write and adding another elsewhere looks
# the same as a move. Each run first checks its own controls.
# Exit codes: 0 pass, 1 violation, 2 bad input, 3 control failure.
"""How product code outside the OrgFS adapter may use CRDT-backed documents (#1682).

    check_crdt_access.py [--base-ref <full SHA>]
    check_crdt_access.py --write-pruned-baseline --base-ref <full SHA>
"""

from __future__ import annotations

import argparse
import ast
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SCAN_ROOT = "src/mobe"
ADAPTER = "src/mobe/core/edge/adapters/storage/replicated_spaces"
BASELINE_RELATIVE_PATH = "scripts/ci/crdt-access-baseline.json"
FULL_SHA = re.compile(r"[0-9a-f]{40}")
RECEIVERS = frozenset({"fs", "_fs", "facade", "_facade", "orgfs", "_orgfs"})
KIND_KEYWORDS = frozenset({"blocks", "atomic_json"})
VERSION_KEYWORDS = frozenset({"expect_version", "base_version", "create_only"})
PORT_KEYWORDS = KIND_KEYWORDS | VERSION_KEYWORDS | {"space_id", "node"}
PORT_READS = frozenset({"read_text", "read_text_snapshot"})
HISTORY_READS = frozenset({"read_status", "read_blocks"})
LEDGER_RULES = frozenset({"R2", "R3"})
TEXT_WRITES: dict[tuple[str, str], int] = {
    ("src/mobe/core/app/application/messaging/orgfs_bridge.py", "_OrgFsBridgeMixin.dispatch_orgfs"): 1,
    ("src/mobe/core/domain/cells/kinds/org/orgfs_migration.py", "OrgContextOrgFsBridge.publish_accepted"): 2,
}

Key = tuple[str, str]


@dataclass(frozen=True, order=True)
class Finding:
    path: str
    line: int
    rule: str
    function: str
    detail: str


def _last_name(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ""


def _is_pycrdt(name: object) -> bool:
    return isinstance(name, str) and (name == "pycrdt" or name.startswith("pycrdt."))


def _local_dicts(function: ast.AST) -> dict[str, ast.Dict]:
    """Names bound exactly once in ``function``, to a dict literal."""

    bound = Counter(
        node.id for node in ast.walk(function) if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)
    )
    return {
        node.targets[0].id: node.value
        for node in ast.walk(function)
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.value, ast.Dict)
        and isinstance(node.targets[0], ast.Name) and bound[node.targets[0].id] == 1
    }


def _keywords(call: ast.Call, dicts: dict[str, ast.Dict]) -> list[tuple[object, ast.expr]]:
    """The call's keywords, with ``**name`` read from a known dict literal."""

    found: list[tuple[object, ast.expr]] = []
    for keyword in call.keywords:
        if keyword.arg is not None:
            found.append((keyword.arg, keyword.value))
        elif isinstance(keyword.value, ast.Name) and keyword.value.id in dicts:
            literal = dicts[keyword.value.id]
            found.extend((key.value, value) for key, value in zip(literal.keys, literal.values, strict=True)
                         if isinstance(key, ast.Constant))
    return found


def _states(keywords: list[tuple[object, ast.expr]], names: frozenset[str]) -> bool:
    return any(
        name in names and not (isinstance(value, ast.Constant) and value.value in (False, None))
        for name, value in keywords
    )


def _is_port_call(call: ast.Call, positional: int) -> bool:
    assert isinstance(call.func, ast.Attribute)
    return (
        _last_name(call.func.value) in RECEIVERS
        or len([item for item in call.args if not isinstance(item, ast.Starred)]) >= positional
        or any(keyword.arg in PORT_KEYWORDS for keyword in call.keywords)
    )


class _Scanner(ast.NodeVisitor):
    def __init__(self, path: str) -> None:
        self.path = path
        self.found: list[Finding] = []
        self.functions: list[str] = []
        self.dicts: dict[str, ast.Dict] = {}
        self.loops = 0

    def _hit(self, node: ast.AST, rule: str, detail: str) -> None:
        function = ".".join(self.functions)
        self.found.append(Finding(self.path, getattr(node, "lineno", 0), rule, function, detail))

    def _scope(self, node: Any) -> None:
        loops, self.loops = self.loops, 0
        dicts, self.dicts = self.dicts, {} if isinstance(node, ast.ClassDef) else _local_dicts(node)
        self.functions.append(node.name)
        self.generic_visit(node)
        self.functions.pop()
        self.loops, self.dicts = loops, dicts

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scope

    def _loop_part(self, *nodes: ast.AST) -> None:
        self.loops += 1
        for node in nodes:
            self.visit(node)
        self.loops -= 1

    def visit_For(self, node: Any) -> None:
        self.visit(node.iter)
        self._loop_part(node.target, *node.body)
        for item in node.orelse:
            self.visit(item)

    visit_AsyncFor = visit_For

    def visit_While(self, node: ast.While) -> None:
        self._loop_part(node.test, *node.body)
        for item in node.orelse:
            self.visit(item)

    def _comprehension(self, node: Any) -> None:
        first, *rest = node.generators
        self.visit(first.iter)
        values = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
        self._loop_part(first.target, *first.ifs, *rest, *values)

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _comprehension

    def visit_Import(self, node: ast.Import) -> None:
        if any(_is_pycrdt(alias.name) for alias in node.names):
            self._hit(node, "R1", "imports pycrdt")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level == 0 and _is_pycrdt(node.module):
            self._hit(node, "R1", "imports pycrdt")

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr == "write_text" and _last_name(node.value) in RECEIVERS:
            self._hit(node, "INDIRECT", "write_text is passed on instead of called")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        values = [*node.args, *(keyword.value for keyword in node.keywords)]
        if any(isinstance(value, ast.Constant) and _is_pycrdt(value.value) for value in values):
            self._hit(node, "R1", "names pycrdt in a call")
        func = node.func
        name = _last_name(func)
        if (
            name == "getattr" and len(node.args) > 1 and _last_name(node.args[0]) in RECEIVERS
            and isinstance(node.args[1], ast.Constant) and node.args[1].value == "write_text"
        ):
            self._hit(node, "INDIRECT", "write_text is fetched by getattr")
        if self.loops and (
            name in HISTORY_READS
            or (name in PORT_READS and isinstance(func, ast.Attribute) and _is_port_call(node, 2))
        ):
            self._hit(node, "R4", f"{name} reads a whole document inside a loop")
        if isinstance(func, ast.Attribute) and name == "write_text":
            if _is_port_call(node, 3):
                keywords = _keywords(node, self.dicts)
                if not _states(keywords, KIND_KEYWORDS):
                    self._hit(node, "R2", "write_text states neither blocks nor atomic_json")
                if not _states(keywords, VERSION_KEYWORDS):
                    self._hit(node, "R3", "write_text states no expect_version, base_version or create_only")
            self.visit(func.value)
        else:
            self.visit(func)
        for value in values:
            self.visit(value)


def scan_source(source: str, relative: str) -> list[Finding]:
    scanner = _Scanner(relative)
    scanner.visit(ast.parse(source, filename=relative))
    return scanner.found


def scan(root: Path) -> list[Finding]:
    files = sorted((root / SCAN_ROOT).rglob("*.py"))
    if not files:
        raise ValueError(f"{SCAN_ROOT} holds no Python files")
    found: list[Finding] = []
    for path in files:
        relative = path.relative_to(root).as_posix()
        if not relative.startswith(ADAPTER + "/"):
            found.extend(scan_source(path.read_text(encoding="utf-8"), relative))
    return sorted(found)


CONTROLS: dict[str, tuple[str, list[str]]] = {
    "import": ("import pycrdt\n", ["R1"]),
    "import from a submodule": ("from pycrdt.store import X\n", ["R1"]),
    "import by string": ("import importlib\nimportlib.import_module('pycrdt')\n", ["R1"]),
    "plain write": ("def f(fs):\n    fs.write_text(s, n, c)\n", ["R2", "R3"]),
    "write without a version": ("def f(fs):\n    fs.write_text(s, n, c, atomic_json=True)\n", ["R3"]),
    "write without a kind": ("def f(fs):\n    fs.write_text(s, n, c, expect_version=v)\n", ["R2"]),
    "defaults state nothing": (
        "def f(fs):\n    fs.write_text(s, n, c, blocks=False, expect_version=None)\n", ["R2", "R3"]),
    "unnamed receiver": ("def f(store):\n    store.write_text(s, n, c)\n", ["R2", "R3"]),
    "keyword arguments": ("def f(store):\n    store.write_text(space_id=s, node=n, content=c)\n", ["R2", "R3"]),
    "hidden arguments": ("def f(self):\n    self._fs.write_text(*args, **options)\n", ["R2", "R3"]),
    "options from one dict literal": (
        "def f(fs):\n    o = {'blocks': True, 'expect_version': v, **more}\n    fs.write_text(s, n, c, **o)\n", []),
    "options with a default": (
        "def f(fs):\n    o = {'blocks': False, 'expect_version': v}\n    fs.write_text(s, n, c, **o)\n", ["R2"]),
    "options assigned twice": (
        "def f(fs):\n    o = {'blocks': True, 'expect_version': v}\n    if x:\n        o = {}\n"
        "    fs.write_text(s, n, c, **o)\n", ["R2", "R3"]),
    "options from elsewhere": (
        "o = {'blocks': True, 'expect_version': v}\ndef f(fs, o):\n    fs.write_text(s, n, c, **o)\n", ["R2", "R3"]),
    "bound method": ("def f(fs):\n    return partial(fs.write_text, s, n, c, blocks=True)\n", ["INDIRECT"]),
    "getattr": ("def f(fs):\n    return getattr(fs, 'write_text')\n", ["INDIRECT"]),
    "read in a loop": ("def f(fs):\n    for n in names:\n        fs.read_text(s, n)\n", ["R4"]),
    "stated write": ("def f(fs):\n    fs.write_text(s, n, c, blocks=True, expect_version=v)\n", []),
    "pathlib": (
        "def f(path):\n    path.write_text('x', encoding='utf-8')\n    (path / 'a').write_text('x', 'utf-8')\n"
        "    for p in path.iterdir():\n        p.read_text('utf-8')\n", []),
    "prose": ('"""pycrdt and fs.write_text(a, b, c)."""\nNAME = "pycrdt"\n', []),
    "loop source": ("def f(fs):\n    for row in load(fs.read_text(s, n)):\n        use(row)\n", []),
}


def control_failures() -> list[str]:
    failures = []
    for name, (source, expected) in CONTROLS.items():
        rules = sorted(finding.rule for finding in scan_source(source, f"{SCAN_ROOT}/control.py"))
        if rules != expected:
            failures.append(f"control {name!r}: expected {expected}, got {rules}")
    return failures


def ledger_counts(found: list[Finding]) -> tuple[Counter[Key], list[dict[str, Any]]]:
    """R2 and R3 per file without the reviewed text writes, and problems in TEXT_WRITES."""

    counts = Counter((item.path, item.rule) for item in found if item.rule in LEDGER_RULES)
    problems: list[dict[str, Any]] = []
    for (path, function), reviewed in sorted(TEXT_WRITES.items()):
        actual = sum(1 for item in found if (item.path, item.function, item.rule) == (path, function, "R2"))
        if actual < reviewed:
            problems.append({"kind": "stale-text-exception", "path": path, "function": function,
                             "count": actual, "reviewed": reviewed})
        counts[path, "R2"] -= min(actual, reviewed)
    return +counts, problems


def _ledger(document: Any) -> Counter[Key]:
    if not isinstance(document, dict) or document.get("schema") != 1:
        raise ValueError("ledger must be an object with schema 1")
    counts: Counter[Key] = Counter()
    for row in document["entries"]:
        key = (row["path"], row["rule"])
        if key in counts or row["rule"] not in LEDGER_RULES:
            raise ValueError(f"invalid ledger row: {row}")
        if type(row["count"]) is not int or row["count"] < 1:
            raise ValueError(f"invalid ledger count: {row}")
        counts[key] = row["count"]
    return counts


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", "--no-replace-objects", "-C", str(root), *args], capture_output=True, check=False)


def _require_commit(root: Path, ref: str) -> None:
    if not FULL_SHA.fullmatch(ref):
        raise ValueError(f"--base-ref must be a full 40-character SHA, got {ref!r}")
    if _git(root, "cat-file", "-e", f"{ref}^{{commit}}").returncode:
        raise ValueError(f"base commit {ref} is not available")


def load_base_ledger(root: Path, ref: str) -> Counter[Key] | None:
    """The ledger at ``ref``; ``None`` when the base predates this check."""

    _require_commit(root, ref)
    blob = _git(root, "show", f"{ref}:{BASELINE_RELATIVE_PATH}")
    return None if blob.returncode else _ledger(json.loads(blob.stdout.decode("utf-8")))


def split_gains(base: Counter[Key], ledger: Counter[Key]) -> tuple[list[Key], list[Key]]:
    """Rows above their base count: those other files' losses cover (moved), and those they do not (grown)."""

    moved: list[Key] = []
    grown: list[Key] = []
    for rule in sorted(LEDGER_RULES):
        keys = sorted(key for key in base.keys() | ledger.keys() if key[1] == rule)
        gains = [key for key in keys if ledger[key] > base[key]]
        covered = sum(ledger[key] for key in keys) <= sum(base[key] for key in keys)
        (moved if covered else grown).extend(gains)
    return moved, grown


def new_loop_reads(root: Path, ref: str, found: list[Finding]) -> list[Finding]:
    """R4 findings above the count the same function had at ``ref``."""

    changed = _git(root, "diff", "--name-only", "--no-renames", "-z", ref, "--", SCAN_ROOT)
    if changed.returncode:
        raise ValueError(f"cannot compare with base commit {ref}")
    paths = set(changed.stdout.decode("utf-8").split("\0"))
    base: Counter[tuple[str, str]] = Counter()
    for path in {item.path for item in found if item.rule == "R4"} & paths:
        blob = _git(root, "show", f"{ref}:{path}")
        if blob.returncode == 0:
            rows = scan_source(blob.stdout.decode("utf-8"), path)
            base.update((item.path, item.function) for item in rows if item.rule == "R4")
    fresh = []
    for item in found:
        if item.rule != "R4" or item.path not in paths:
            continue
        if base[item.path, item.function] > 0:
            base[item.path, item.function] -= 1
        else:
            fresh.append(item)
    return fresh


def render(counts: Counter[Key]) -> str:
    rows = [{"path": path, "rule": rule, "count": count} for (path, rule), count in sorted(counts.items())]
    body = ",\n".join("    " + json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in rows)
    return '{\n  "schema": 1,\n  "entries": [\n' + body + ("\n" if rows else "") + "  ]\n}\n"


def check(root: Path, base_ref: str | None) -> dict[str, Any]:
    found = scan(root)
    violations: list[dict[str, Any]] = [
        {"kind": item.rule, "path": item.path, "line": item.line, "detail": item.detail}
        for item in found if item.rule in {"R1", "INDIRECT"}
    ]
    current, problems = ledger_counts(found)
    violations.extend(problems)
    allowed = _ledger(json.loads((root / BASELINE_RELATIVE_PATH).read_text(encoding="utf-8")))
    for key in sorted(current.keys() | allowed.keys()):
        path, rule = key
        if current[key] > allowed[key]:
            sites = [f"{item.line}: {item.detail}" for item in found if (item.path, item.rule) == key]
            violations.append({"kind": rule, "path": path, "count": current[key], "allowed": allowed[key],
                               "sites": sites})
        elif current[key] < allowed[key]:
            violations.append({"kind": "stale-ledger-row", "path": path, "rule": rule, "count": current[key],
                               "ledger": allowed[key]})
    reminders: list[Finding] = []
    moved: list[Key] = []
    if base_ref is not None:
        base = load_base_ledger(root, base_ref)
        if base is not None:
            moved, grown = split_gains(base, allowed)
            violations.extend(
                {"kind": "ledger-growth", "path": path, "rule": rule, "count": allowed[path, rule],
                 "base": base[path, rule]}
                for path, rule in grown
            )
        reminders = new_loop_reads(root, base_ref, found)
    return {
        "status": "FAIL" if violations else "PASS",
        "ledger": {rule: sum(n for (_path, name), n in allowed.items() if name == rule) for rule in ("R2", "R3")},
        "violations": violations,
        "moved": [{"path": path, "rule": rule, "count": allowed[path, rule]} for path, rule in moved],
        "reminders": [{"path": item.path, "line": item.line, "detail": item.detail} for item in reminders],
    }


def write_pruned(root: Path, base_ref: str) -> int:
    """Write the scan as the ledger; refuse when a rule's total exceeds the base ledger."""

    base = load_base_ledger(root, base_ref)
    current, _problems = ledger_counts(scan(root))
    grown = [] if base is None else split_gains(base, current)[1]
    if grown:
        print(json.dumps({"status": "FAIL", "grown": grown}, indent=2))
        return 1
    (root / BASELINE_RELATIVE_PATH).write_text(render(current), encoding="utf-8")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CRDT access gate")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--base-ref", help="full 40-character SHA of the PR base")
    parser.add_argument("--write-pruned-baseline", action="store_true")
    args = parser.parse_args(argv)
    if args.write_pruned_baseline and not args.base_ref:
        parser.error("--write-pruned-baseline needs --base-ref")
    failures = control_failures()
    if failures:
        print("\n".join(f"check_crdt_access: {line}" for line in failures), file=sys.stderr)
        return 3
    root = args.root.resolve()
    try:
        if args.write_pruned_baseline:
            return write_pruned(root, args.base_ref)
        report = check(root, args.base_ref)
    except (OSError, ValueError, KeyError, TypeError, SyntaxError) as error:
        print(json.dumps({"status": "ERROR", "error": str(error)}), file=sys.stderr)
        return 2
    for item in report["moved"]:
        print(f"::notice file={item['path']},title=CRDT access ledger::{item['rule']} rows moved here, "
              f"now {item['count']}; check that this is moved code and not a new write")
    for item in report["reminders"]:
        print(f"::warning file={item['path']},line={item['line']},title=CRDT access R4::{item['detail']}")
    print(json.dumps(report, indent=2, ensure_ascii=False) if report["violations"] else json.dumps(
        {"status": "PASS", "ledger": report["ledger"], "controls": len(CONTROLS), "reminders": len(report["reminders"])}))
    return 1 if report["violations"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
