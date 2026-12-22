#!/usr/bin/env python3
"""Shrink-only gate for the test modules that still leave actor engines open (#1761).

``tests/support/engine_guard`` counts, per test module, the engines opened and
not shut down, and fails a module that leaves more than its row in
``scripts/ci/engine-leaks-baseline.json`` allows.  This check keeps that ledger
honest without running a test:

- a row names an existing test module and a positive count;
- with ``--base-ref <40-hex SHA>`` no row may be new or higher than in the base
  ledger, so a new leak cannot be added together with its row.  A base without
  the ledger is the first enablement and allows the committed rows.

A row whose module became clean fails in the test run itself: the guard asks for
the row to be deleted once every test of the file ran and passed in one process.
A row that is only too high does not fail; lower it by hand.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LEDGER = "scripts/ci/engine-leaks-baseline.json"


def parse(text: str) -> dict[str, int]:
    rows = json.loads(text)["modules"]
    if not isinstance(rows, dict):
        raise ValueError("modules must be an object")
    for module, count in rows.items():
        if type(count) is not int or count < 1:
            raise ValueError(f"{module}: the count must be a positive integer")
    return rows


def _git(root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "--no-replace-objects", *arguments],
        cwd=root, capture_output=True, text=True, check=False,
    )


def base_ledger(root: Path, base_ref: str) -> dict[str, int] | None:
    if not re.fullmatch(r"[0-9a-f]{40}", base_ref):
        raise ValueError("--base-ref must be a full 40-character commit SHA")
    listed = _git(root, "ls-tree", "--name-only", base_ref, "--", LEDGER)
    if listed.returncode != 0:
        raise ValueError(f"cannot read the base commit: {listed.stderr.strip()}")
    if not listed.stdout.strip():
        return None
    shown = _git(root, "show", f"{base_ref}:{LEDGER}")
    if shown.returncode != 0:
        raise ValueError(f"cannot read the base ledger: {shown.stderr.strip()}")
    return parse(shown.stdout)


def problems(rows: dict[str, int], base: dict[str, int] | None, root: Path) -> list[str]:
    found = [f"{module}: no such test module; delete the row" for module in rows if not (root / module).is_file()]
    for module, count in rows.items() if base is not None else ():
        if count > base.get(module, 0):
            found.append(f"{module}: {count} engine(s), base allows {base.get(module, 0)}; the ledger only shrinks")
    return found


def main(argv: list[str] | None = None, *, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-ref")
    options = parser.parse_args(argv)
    try:
        rows = parse((root / LEDGER).read_text(encoding="utf-8"))
        base = base_ledger(root, options.base_ref) if options.base_ref else None
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"engine leak ledger: {error}", file=sys.stderr)
        return 1
    found = problems(rows, base, root)
    for line in found:
        print(f"engine leak ledger: {line}", file=sys.stderr)
    print(f"engine leak ledger: {len(rows)} module(s), {sum(rows.values())} engine(s), {len(found)} problem(s)")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
