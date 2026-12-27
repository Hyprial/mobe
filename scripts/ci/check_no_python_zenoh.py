#!/usr/bin/env python3
"""Shrink-only AST gate for Python Zenoh and the retired Python adapter.

Every Python source file is scanned except the historical ``docs/notes`` and
``scripts/archived`` trees. Local environments and VCS metadata are not source
files and are skipped. Findings are counted by ``(path, kind, subject)`` rather
than line number. The current ledger must exactly match the scan; with a full
base SHA it must also be a row-and-count subset of the base ledger. A base from before
the ledger is replaced by the first parent of HEAD: CI tests a merge commit, and
its first parent is the target branch.

``--write-pruned-ledger --base-ref <full SHA>`` is the ledger generator. First
enablement writes the exact scan. Later updates refuse new findings and retain
only rows still present in both the scan and the base. ``--final`` additionally
rejects the ``eclipse-zenoh`` distribution in ``pyproject.toml`` and ``uv.lock``.
"""

from __future__ import annotations

import argparse
import ast
from collections import Counter
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
LEDGER_PATH = "scripts/ci/no-python-zenoh-ledger.json"
FULL_SHA = re.compile(r"[0-9a-f]{40}")
LEGACY_MODULE = re.compile(r"^mobe\..*\.transport\.transport\.zenoh(?:\..*)?$")
LEGACY_NAMES = frozenset({"ZenohTransport", "ZenohConfig"})
SKIPPED_PARTS = frozenset({".git", ".venv", "node_modules", "__pycache__"})
Key = tuple[str, str, str]


def _module_finding(module: str, *, dynamic: bool) -> tuple[str, str] | None:
    if module == "zenoh" or module.startswith("zenoh."):
        return ("dynamic-zenoh" if dynamic else "import-zenoh", module)
    if LEGACY_MODULE.fullmatch(module):
        return "legacy-module", module
    return None


def scan_source(path: str, text: str) -> Counter[Key]:
    tree = ast.parse(text, filename=path)
    found: Counter[Key] = Counter()
    importlib_aliases = {"importlib"}
    import_module_aliases = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "importlib" and alias.asname:
                    importlib_aliases.add(alias.asname)
        elif isinstance(node, ast.ImportFrom) and node.module == "importlib":
            for alias in node.names:
                if alias.name == "import_module":
                    import_module_aliases.add(alias.asname or alias.name)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                finding = _module_finding(alias.name, dynamic=False)
                if finding:
                    found[path, *finding] += 1
                if alias.name.rpartition(".")[2] in LEGACY_NAMES:
                    found[path, "legacy-name", alias.name.rpartition(".")[2]] += 1
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                finding = _module_finding(node.module, dynamic=False)
                if finding:
                    found[path, *finding] += 1
            for alias in node.names:
                if alias.name in LEGACY_NAMES:
                    found[path, "legacy-name", alias.name] += 1
        elif isinstance(node, ast.Call) and node.args:
            function = node.func
            dynamic = isinstance(function, ast.Name) and function.id == "__import__"
            dynamic = dynamic or (
                isinstance(function, ast.Attribute)
                and function.attr == "import_module"
                and isinstance(function.value, ast.Name)
                and function.value.id in importlib_aliases
            )
            dynamic = dynamic or isinstance(function, ast.Name) and function.id in import_module_aliases
            if dynamic and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                finding = _module_finding(node.args[0].value, dynamic=True)
                if finding:
                    found[path, *finding] += 1
    return found


def scan(root: Path) -> Counter[Key]:
    found: Counter[Key] = Counter()
    for source in sorted(root.rglob("*.py")):
        relative = source.relative_to(root).as_posix()
        parts = Path(relative).parts
        if SKIPPED_PARTS.intersection(parts):
            continue
        if parts[:2] == ("docs", "notes") or parts[:2] == ("scripts", "archived"):
            continue
        found.update(scan_source(relative, source.read_text(encoding="utf-8")))
    return found


def _ledger(document) -> Counter[Key]:
    if not isinstance(document, dict) or document.get("schema") != 1:
        raise ValueError("ledger must be an object with schema 1")
    if set(document) != {"schema", "entries"} or not isinstance(document["entries"], list):
        raise ValueError("ledger has an invalid shape")
    counts: Counter[Key] = Counter()
    for row in document["entries"]:
        if not isinstance(row, dict) or set(row) != {"path", "kind", "subject", "count"}:
            raise ValueError(f"invalid ledger row: {row}")
        key = (row["path"], row["kind"], row["subject"])
        if not all(isinstance(value, str) and value for value in key) or key in counts:
            raise ValueError(f"invalid ledger row: {row}")
        if type(row["count"]) is not int or row["count"] < 1:
            raise ValueError(f"invalid ledger count: {row}")
        counts[key] = row["count"]
    return counts


def load_ledger(path: Path) -> Counter[Key]:
    return _ledger(json.loads(path.read_text(encoding="utf-8")))


def load_base_ledger(root: Path, ref: str) -> Counter[Key] | None:
    if not FULL_SHA.fullmatch(ref):
        raise ValueError(f"--base-ref must be a full 40-character SHA, got {ref!r}")
    exists = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(root), "cat-file", "-e", f"{ref}^{{commit}}"],
        capture_output=True,
        check=False,
    )
    if exists.returncode:
        raise ValueError(f"base commit {ref} is not available")
    for commit in (ref, "HEAD^1"):
        blob = subprocess.run(
            ["git", "--no-replace-objects", "-C", str(root), "show", f"{commit}:{LEDGER_PATH}"],
            capture_output=True,
            check=False,
        )
        if not blob.returncode:
            return _ledger(json.loads(blob.stdout.decode("utf-8")))
    return None


def render(counts: Counter[Key]) -> str:
    rows = [
        {"path": path, "kind": kind, "subject": subject, "count": count}
        for (path, kind, subject), count in sorted(counts.items())
        if count > 0
    ]
    body = ",\n".join("    " + json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in rows)
    return '{\n  "schema": 1,\n  "entries": [\n' + body + ("\n" if rows else "") + "  ]\n}\n"


def _violation(kind: str, key: Key, **details) -> dict:
    path, finding, subject = key
    return {"kind": kind, "path": path, "finding": finding, "subject": subject, **details}


def check(root: Path, ledger_path: Path, base_ref: str | None = None, *, final: bool = False) -> dict:
    current = scan(root)
    allowed = load_ledger(ledger_path) if ledger_path.exists() else Counter()
    violations = []
    for key, count in sorted(current.items()):
        if count > allowed[key]:
            violations.append(_violation("new-import", key, count=count, allowed=allowed[key]))
    for key, count in sorted(allowed.items()):
        if current[key] < count:
            violations.append(_violation("stale-ledger-row", key, count=current[key], ledger=count))
    base_rows = None
    if base_ref is not None:
        base_rows = load_base_ledger(root, base_ref)
        if base_rows is None:
            if +allowed != +current:
                violations.append({"kind": "first-ledger-mismatch"})
        else:
            for key, count in sorted(allowed.items()):
                if count > base_rows[key]:
                    violations.append(_violation("ledger-growth", key, count=count, base=base_rows[key]))
    if final:
        for relative, kind in (("pyproject.toml", "python-dependency"), ("uv.lock", "lock-dependency")):
            if "eclipse-zenoh" in (root / relative).read_text(encoding="utf-8"):
                violations.append({"kind": kind, "path": relative})
    return {
        "status": "FAIL" if violations else "PASS",
        "entries": len(+allowed),
        "occurrences": sum(allowed.values()),
        "base_entries": None if base_rows is None else len(+base_rows),
        "violations": violations,
    }


def write_pruned(root: Path, ledger_path: Path, base_ref: str) -> int:
    base_rows = load_base_ledger(root, base_ref)
    current = scan(root)
    if base_rows is None:
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        ledger_path.write_text(render(current), encoding="utf-8")
        return 0
    grown = [key for key, count in current.items() if count > base_rows[key]]
    if grown:
        for key in sorted(grown):
            print(json.dumps(_violation("ledger-growth", key), sort_keys=True), file=sys.stderr)
        return 1
    ledger_path.write_text(render(current & base_rows), encoding="utf-8")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reject new Python Zenoh imports")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--base-ref", help="full 40-character SHA of the PR base")
    parser.add_argument("--write-pruned-ledger", action="store_true")
    parser.add_argument("--final", action="store_true")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    ledger_path = root / LEDGER_PATH
    try:
        if args.write_pruned_ledger:
            if not args.base_ref:
                parser.error("--write-pruned-ledger needs --base-ref")
            if args.final:
                parser.error("--write-pruned-ledger does not take --final")
            return write_pruned(root, ledger_path, args.base_ref)
        report = check(root, ledger_path, args.base_ref, final=args.final)
    except (OSError, ValueError, KeyError, SyntaxError, json.JSONDecodeError) as error:
        print(json.dumps({"status": "ERROR", "error": str(error)}), file=sys.stderr)
        return 2
    if report["violations"]:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(json.dumps({key: report[key] for key in ("status", "entries", "occurrences")}))
    return 1 if report["violations"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
