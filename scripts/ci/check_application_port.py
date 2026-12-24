#!/usr/bin/env python3
"""Zero-tolerance gate: edge.api uses the daemon application only through typed ports.

Design: docs/design/application-port-2026-12-20.md section 5 (#1357, #1411).
Decision (2026-12-24, #1414): #2352 emptied the ledger. Every counted access
now fails. The gate workflow's legacy ``--base-ref`` remains accepted so its
existing step can run unchanged. The scan depends only on the current tree
and fails if no Python files are scanned or no port classes are found.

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
  ``operator.methodcaller`` call in the tree.

Receivers also include (2026-12-20, review of #1417):

- a name bound by a plain ``name = <receiver>`` assignment, in that scope;
  rebinding it to anything else ends it;
- inside a class, ``self.<attr>`` when the class declares ``attr`` with a port
  annotation (class body or ``self.attr: Port = ...``) or assigns a receiver
  to it.  The class is scanned until that set stops growing, so the method
  order does not matter.

The receiver name table comes from the inventory scan in
``docs/notes/core-boundary-2026-12-20`` and only grows through review. Port
annotations are the primary receiver signal.
"""

from __future__ import annotations

import argparse
import ast
import json
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SCAN_ROOT = "src/mobe/core/edge/api"
PORTS_ROOT = "src/mobe/core/edge/api/ports"
RECEIVER_NAMES = frozenset({"app", "application", "daemon_app", "_app"})
ATTR_BUILTINS = frozenset({"getattr", "hasattr", "setattr", "delattr"})
OPERATOR_DYNAMIC = frozenset({"attrgetter", "methodcaller"})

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


def _scan(root: Path, ports: frozenset[str]) -> tuple[Counter[Key], int]:
    counts: Counter[Key] = Counter()
    scanned_files = 0
    base = root / SCAN_ROOT
    for path in sorted(base.rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        if relative.startswith(PORTS_ROOT + "/"):
            continue
        scanner = _Scanner(ports)
        scanner.visit(ast.parse(path.read_text(encoding="utf-8"), filename=relative))
        scanned_files += 1
        for (name, kind), count in scanner.found.items():
            counts[relative, name, kind] += count
    return counts, scanned_files


def scan(root: Path) -> Counter[Key]:
    """Count every access to an app receiver under ``SCAN_ROOT``."""

    counts, _ = _scan(root, port_names(root))
    return counts


def check(root: Path) -> dict[str, Any]:
    ports = port_names(root)
    counts, scanned_files = _scan(root, ports)
    errors: list[str] = []
    if not scanned_files:
        errors.append(f"No Python files scanned under {SCAN_ROOT} (excluding ports)")
    if not ports:
        errors.append(f"No port classes found under {PORTS_ROOT}")
    return {
        "status": "FAIL" if counts or errors else "PASS",
        "scanned_files": scanned_files,
        "occurrences": sum(counts.values()),
        "violations": [
            {"path": path, "name": name, "kind": kind, "count": count}
            for (path, name, kind), count in sorted(counts.items())
        ],
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="edge.api application port gate")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--base-ref", help=argparse.SUPPRESS)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    report = check(args.root.resolve())
    failed = report["status"] == "FAIL"
    text = json.dumps(report, indent=2 if failed else None, ensure_ascii=False)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
