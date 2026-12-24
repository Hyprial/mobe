#!/usr/bin/env python3
"""Require a new number for each method whose contract change breaks an installed app.

An app compares its own number for a method with the daemon's and switches off only the
methods that differ.  A number is raised only when an app built before the change would fail:

- parameters: a new required one, a removed one, a narrower type, value or limit;
- results: a removed field, a field that is no longer always there, a different type.

Additions never count, and neither does a removed method: the app finds it missing and
switches it off.  A field that keeps its shape and changes its meaning is invisible here:
whoever changes it raises the number.  The structural rules come from
``check_daemon_contract_diff``; this file only gives them a direction, because a result
may become narrower and a parameter may become wider without breaking anybody.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_daemon_contract_diff import (  # noqa: E402
    DEFAULT_HEAD, ROOT, _base_document_from_ref, _git_text, _load, _methods, _schema_findings,
)

COMPAT_FILE = "src/mobe/kernel/impl/contracts/daemon/page_access/compat.py"
_TABLE = re.compile(r"^METHOD_COMPAT\b[^=\n]*=\s*MappingProxyType\((\{.*?\})\)", re.MULTILINE | re.DOTALL)
_RESULT_LOSSES = {"property was removed", "a required field was removed", "schema shape is not an object"}


def _types(schema: Any) -> set[str]:
    value = schema.get("type") if isinstance(schema, dict) else None
    return set(value) if isinstance(value, list) else {value} if isinstance(value, str) else set()


def _result_findings(old: Any, new: Any, where: str) -> list[str]:
    found = [f"{item.where}: {item.detail}" for item in _schema_findings(old, new, where) if item.detail in _RESULT_LOSSES]
    return found + _new_types(old, new, where)


def _new_types(old: Any, new: Any, where: str) -> list[str]:
    if not isinstance(old, dict) or not isinstance(new, dict):
        return []
    before, after = _types(old), _types(new)
    found = [f"{where}.type: a result may now have another type"] if before and after - before else []
    for key in ("properties",):
        fields, others = old.get(key), new.get(key)
        if isinstance(fields, dict) and isinstance(others, dict):
            for name in sorted(set(fields) & set(others)):
                found += _new_types(fields[name], others[name], f"{where}.{key}.{name}")
    if "items" in old and "items" in new:
        found += _new_types(old["items"], new["items"], f"{where}.items")
    return found


def breaking(base: dict[str, Any], head: dict[str, Any]) -> dict[str, list[str]]:
    """Per method, every change that an app built on ``base`` cannot survive against ``head``."""

    before = {name: entry for name, entry in _methods(base).items() if entry.get("httpExposed")}
    after = {name: entry for name, entry in _methods(head).items() if entry.get("httpExposed")}
    found: dict[str, list[str]] = {}
    for name in sorted(set(before) & set(after)):
        old, new = before[name], after[name]
        changes = [
            f"{item.where}: {item.detail}"
            for item in _schema_findings(old.get("paramsSchema"), new.get("paramsSchema"), f"method {name}.params")
            if item.severity == "BREAKING"
        ]
        changes += _result_findings(old.get("resultSchema"), new.get("resultSchema"), f"method {name}.result")
        if changes:
            found[name] = changes
    return found


def numbers(text: str) -> dict[str, int]:
    match = _TABLE.search(text)
    table = ast.literal_eval(match.group(1)) if match else None
    if not isinstance(table, dict) or any(type(value) is not int or value < 2 for value in table.values()):
        raise ValueError(f"METHOD_COMPAT in {COMPAT_FILE} is not a table of numbers above 1")
    return table


def _base_numbers(ref: str) -> dict[str, int] | None:
    commit = _git_text("merge-base", ref, "HEAD")
    if not _git_text("ls-tree", "--full-tree", "--name-only", commit, COMPAT_FILE):
        return None
    text = _git_text("show", f"{commit}:{COMPAT_FILE}")
    return numbers(text) if "METHOD_COMPAT" in text else None


def refusals(old: dict[str, int] | None, new: dict[str, int], found: dict[str, list[str]]) -> list[str]:
    if old is None:
        return []
    lost = [f"{name}: its number went back from {value}" for name, value in old.items() if new.get(name, 1) < value]
    return lost + [
        f"{name}: this breaks installed apps; set it to {old.get(name, 1) + 1}, or keep the old shape"
        for name in found if new.get(name, 1) == old.get(name, 1)
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", required=True)
    args = parser.parse_args(argv)
    try:
        old = _base_numbers(args.base_ref)
        new = numbers((ROOT / COMPAT_FILE).read_text(encoding="utf-8"))
        found = breaking(_base_document_from_ref(args.base_ref), _load(DEFAULT_HEAD))
    except (OSError, SyntaxError, ValueError) as error:
        print(f"method-compat: OPERATIONAL: {error}", file=sys.stderr)
        return 2
    for changes in found.values():
        for change in changes:
            print(f"breaks installed apps: {change}")
    print(f"method-compat: {len(found)} method(s) changed; numbers above 1: {len(new)}")
    refused = refusals(old, new, found)
    for item in refused:
        print(f"method-compat: {COMPAT_FILE}: {item}", file=sys.stderr)
    return 1 if refused else 0


if __name__ == "__main__":
    raise SystemExit(main())
