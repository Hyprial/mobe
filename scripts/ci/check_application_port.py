#!/usr/bin/env python3
"""Shrink-only gate: edge.api uses the daemon application only through typed ports.

Design: docs/design/application-port-2026-12-20.md section 5 (#1357, #1411).

Inside ``src/mobe/core/edge/api`` an *app receiver* is

- a name in ``RECEIVER_NAMES`` (``app``, ``application``, ``daemon_app``,
  ``_app``), or an attribute with one of those names (``self._app``,
  ``ctx.app``);
- a parameter or annotated variable whose annotation names a Protocol
  defined under ``src/mobe/core/edge/api/ports``.

Three kinds of access are counted, each with an occurrence count per
``(path, name, kind)``:

- ``attribute``: ``<receiver>._name`` (read, write or call);
- ``string``: ``getattr``/``hasattr``/``setattr``/``delattr`` on a receiver
  with a constant name, public or private;
- ``dynamic``: the same builtins with a non-constant name, ``vars(receiver)``,
  ``<receiver>.__dict__``, and any ``operator.attrgetter`` or
  ``operator.methodcaller`` call in the tree.  This kind has no ledger
  allowance: one occurrence fails the run.

Ledger: ``scripts/ci/application-port-baseline.json``.  A scan count above
the ledger fails; a ledger row above the scan is stale and fails until it is
pruned with ``--write-pruned-baseline``.  With ``--base-ref <40-hex SHA>`` the
committed ledger must not exceed the base ledger, so a violation cannot be
added together with its ledger row.  When the base has no ledger (first
enablement) the committed ledger must equal the scan exactly.

Receivers also include (2026-12-20, review of #1417):

- a name bound by a plain ``name = <receiver>`` assignment, in that scope;
  rebinding it to anything else ends it;
- inside a class, ``self.<attr>`` when the class declares ``attr`` with a port
  annotation (class body or ``self.attr: Port = ...``) or assigns a receiver
  to it.  The class is scanned until that set stops growing, so the method
  order does not matter.

Decision (2026-12-20, first version): the receiver name table equals the
inventory scan in docs/notes/core-boundary-2026-12-20, so the first ledger
reproduces that inventory.  The name table only grows through review; port
annotations are the primary receiver signal once ports exist.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SCAN_ROOT = "src/mobe/core/edge/api"
PORTS_ROOT = "src/mobe/core/edge/api/ports"
BASELINE_RELATIVE_PATH = "scripts/ci/application-port-baseline.json"
RECEIVER_NAMES = frozenset({"app", "application", "daemon_app", "_app"})
ATTR_BUILTINS = frozenset({"getattr", "hasattr", "setattr", "delattr"})
OPERATOR_DYNAMIC = frozenset({"attrgetter", "methodcaller"})
FULL_SHA = re.compile(r"[0-9a-f]{40}")

Key = tuple[str, str, str]


def _annotation_names(node: ast.expr | None) -> set[str]:
    if node is None:
        return set()
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            node = ast.parse(node.value, mode="eval").body
        except SyntaxError:
            return set()
    names: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            names.add(child.id)
        elif isinstance(child, ast.Attribute):
            names.add(child.attr)
    return names


def port_names(root: Path) -> frozenset[str]:
    """Class names defined under the ports package (the Protocols)."""

    base = root / PORTS_ROOT
    if not base.is_dir():
        return frozenset()
    names: set[str] = set()
    for path in sorted(base.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ClassDef):
                names.add(node.name)
    return frozenset(names)


class _Scanner(ast.NodeVisitor):
    def __init__(self, ports: frozenset[str]) -> None:
        self.ports = ports
        self.typed: list[set[str]] = [set()]
        self.classes: list[set[str]] = []
        self.found: Counter[tuple[str, str]] = Counter()

    def _is_receiver(self, node: ast.expr) -> bool:
        if isinstance(node, ast.Name):
            return node.id in RECEIVER_NAMES or any(node.id in scope for scope in self.typed)
        if isinstance(node, ast.Attribute):
            if node.attr in RECEIVER_NAMES:
                return True
            return bool(
                self.classes
                and isinstance(node.value, ast.Name)
                and node.value.id == "self"
                and node.attr in self.classes[-1]
            )
        return False

    @staticmethod
    def _self_attribute(node: ast.expr) -> str | None:
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self":
            return node.attr
        return None

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        for base in (*node.bases, *node.keywords):
            self.visit(base)
        attributes = {
            statement.target.id
            for statement in node.body
            if isinstance(statement, ast.AnnAssign)
            and isinstance(statement.target, ast.Name)
            and self._typed(statement.annotation)
        }
        self.classes.append(attributes)
        counted, size = self.found, -1
        while size != len(attributes):
            size = len(attributes)
            self.found = Counter()
            self.typed.append(set())
            for statement in node.body:
                self.visit(statement)
            self.typed.pop()
        self.found = counted
        self.typed.append(set())
        for statement in node.body:
            self.visit(statement)
        self.typed.pop()
        self.classes.pop()

    def visit_Assign(self, node: ast.Assign) -> None:
        self.generic_visit(node)
        receiver = self._is_receiver(node.value)
        for target in node.targets:
            if isinstance(target, ast.Name):
                if receiver:
                    self.typed[-1].add(target.id)
                else:
                    self.typed[-1].discard(target.id)
            elif receiver and self.classes and (name := self._self_attribute(target)):
                self.classes[-1].add(name)

    def _typed(self, annotation: ast.expr | None) -> bool:
        return bool(self.ports and _annotation_names(annotation) & self.ports)

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        args = node.args
        scope = {
            arg.arg
            for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg)
            if arg is not None and self._typed(arg.annotation)
        }
        self.typed.append(scope)
        for statement in node.body:
            self.visit(statement)
        self.typed.pop()

    visit_FunctionDef = _visit_function
    visit_AsyncFunctionDef = _visit_function

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        typed = self._typed(node.annotation) or (node.value is not None and self._is_receiver(node.value))
        if isinstance(node.target, ast.Name) and typed:
            self.typed[-1].add(node.target.id)
        elif typed and self.classes and (name := self._self_attribute(node.target)):
            self.classes[-1].add(name)
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if self._is_receiver(node.value):
            if node.attr == "__dict__":
                self.found["__dict__", "dynamic"] += 1
            elif node.attr.startswith("_") and not node.attr.startswith("__"):
                self.found[node.attr, "attribute"] += 1
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
        if name in OPERATOR_DYNAMIC:
            self.found[name, "dynamic"] += 1
        elif isinstance(func, ast.Name) and node.args and self._is_receiver(node.args[0]):
            if name == "vars":
                self.found["vars", "dynamic"] += 1
            elif name in ATTR_BUILTINS:
                target = node.args[1] if len(node.args) > 1 else None
                if isinstance(target, ast.Constant) and isinstance(target.value, str):
                    self.found[target.value, "string"] += 1
                else:
                    self.found[name, "dynamic"] += 1
        self.generic_visit(node)


def scan(root: Path) -> Counter[Key]:
    """Count every access to an app receiver under ``SCAN_ROOT``."""

    ports = port_names(root)
    counts: Counter[Key] = Counter()
    base = root / SCAN_ROOT
    for path in sorted(base.rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        if relative.startswith(PORTS_ROOT + "/"):
            continue
        scanner = _Scanner(ports)
        scanner.visit(ast.parse(path.read_text(encoding="utf-8"), filename=relative))
        for (name, kind), count in scanner.found.items():
            counts[relative, name, kind] += count
    return counts


def _ledger(document: Any) -> Counter[Key]:
    if not isinstance(document, dict) or document.get("schema") != 1:
        raise ValueError("ledger must be an object with schema 1")
    counts: Counter[Key] = Counter()
    for row in document.get("entries", []):
        key = (row["path"], row["name"], row["kind"])
        if key in counts or row["kind"] not in {"attribute", "string"}:
            raise ValueError(f"invalid ledger row: {row}")
        if not isinstance(row["count"], int) or row["count"] < 1:
            raise ValueError(f"invalid ledger count: {row}")
        counts[key] = row["count"]
    return counts


def load_ledger(path: Path) -> Counter[Key]:
    return _ledger(json.loads(path.read_text(encoding="utf-8")))


def load_base_ledger(root: Path, ref: str) -> Counter[Key] | None:
    """The ledger at ``ref``; ``None`` when the base predates the gate."""

    if not FULL_SHA.fullmatch(ref):
        raise ValueError(f"--base-ref must be a full 40-character SHA, got {ref!r}")
    exists = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(root), "cat-file", "-e", ref],
        capture_output=True, check=False,
    )
    if exists.returncode:
        raise ValueError(f"base commit {ref} is not available")
    blob = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(root), "show", f"{ref}:{BASELINE_RELATIVE_PATH}"],
        capture_output=True, check=False,
    )
    if blob.returncode:
        return None
    return _ledger(json.loads(blob.stdout.decode("utf-8")))


def render(counts: Counter[Key]) -> str:
    rows = [
        {"path": path, "name": name, "kind": kind, "count": count}
        for (path, name, kind), count in sorted(counts.items())
        if count > 0
    ]
    body = ",\n".join("    " + json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in rows)
    return '{\n  "schema": 1,\n  "entries": [\n' + body + ("\n" if rows else "") + "  ]\n}\n"


def check(root: Path, ledger_path: Path, base_ref: str | None) -> dict[str, Any]:
    current = scan(root)
    violations: list[dict[str, Any]] = []
    for (path, name, kind), count in sorted(current.items()):
        if kind == "dynamic":
            violations.append({"kind": "dynamic-access", "path": path, "name": name, "count": count})
    allowed = load_ledger(ledger_path) if ledger_path.exists() else Counter()
    for key, count in sorted(current.items()):
        if key[2] != "dynamic" and count > allowed[key]:
            violations.append({"kind": "new-access", "path": key[0], "name": key[1],
                               "access": key[2], "count": count, "allowed": allowed[key]})
    for key, count in sorted(allowed.items()):
        if current[key] < count:
            violations.append({"kind": "stale-ledger-row", "path": key[0], "name": key[1],
                               "access": key[2], "count": current[key], "ledger": count})
    base_rows = None
    if base_ref is not None:
        base_rows = load_base_ledger(root, base_ref)
        if base_rows is None:
            if +allowed != +Counter({k: v for k, v in current.items() if k[2] != "dynamic"}):
                violations.append({"kind": "first-ledger-mismatch",
                                   "detail": "the first ledger must equal the scan exactly"})
        else:
            for key, count in sorted(allowed.items()):
                if count > base_rows[key]:
                    violations.append({"kind": "ledger-growth", "path": key[0], "name": key[1],
                                       "access": key[2], "count": count, "base": base_rows[key]})
    return {
        "status": "FAIL" if violations else "PASS",
        "entries": len(+allowed),
        "occurrences": sum(allowed.values()),
        "base_entries": None if base_rows is None else len(+base_rows),
        "violations": violations,
    }


def write_pruned(root: Path, ledger_path: Path, base_ref: str) -> int:
    """Write ``min(scan, base ledger)``; refuse when the scan exceeds the base."""

    base_rows = load_base_ledger(root, base_ref)
    current = Counter({k: v for k, v in scan(root).items() if k[2] != "dynamic"})
    if base_rows is None:
        ledger_path.write_text(render(current), encoding="utf-8")
        return 0
    grown = [key for key, count in current.items() if count > base_rows[key]]
    if grown:
        print(json.dumps({"status": "FAIL", "grown": [list(k) for k in sorted(grown)]}, indent=2))
        return 1
    ledger_path.write_text(render(current & base_rows), encoding="utf-8")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="edge.api application port gate")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--base-ref", help="full 40-character SHA of the PR base")
    parser.add_argument("--write-pruned-baseline", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    ledger_path = root / BASELINE_RELATIVE_PATH
    try:
        if args.write_pruned_baseline:
            if not args.base_ref:
                parser.error("--write-pruned-baseline needs --base-ref")
            return write_pruned(root, ledger_path, args.base_ref)
        report = check(root, ledger_path, args.base_ref)
    except (ValueError, KeyError, json.JSONDecodeError) as error:
        print(json.dumps({"status": "ERROR", "error": str(error)}), file=sys.stderr)
        return 2
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text if report["violations"] else json.dumps({k: report[k] for k in ("status", "entries", "occurrences")}))
    return 1 if report["violations"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
