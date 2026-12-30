#!/usr/bin/env python3
# Decision record (file header; no inline comments by repository rule):
# - Design: docs/design/native-only-actor-backend-2026-12-21.md section 3.
#   The gate accepts no skipped job, so native-conformance always starts and
#   this script selects its steps. ``scope`` decides, ``verify`` proves.
# - scope fails open to work, never to silence: a push, an unknown event or a
#   comparison that cannot be verified selects the run. Only a verified pull
#   request diff without an engine input reports NATIVE_CONFORMANCE_NOT_SELECTED,
#   which means "did not run" and is not a conformance PASS.
# - verify runs on every path. A step condition that reads a missing output is
#   false, so all conditional steps would be skipped and the job would be green;
#   verify therefore accepts only the literal "false", or "true" together with
#   both result files.
# - The pull request diff is docs_only.pull_request_diff, the reader the pytest
#   selector uses, so both classify the same two-parent merge.
# - INPUT_PREFIXES and INPUT_FILES are the import and build closure of the
#   engine. A new direct input of the engine must be added here;
#   tests/tooling/ci/rustify/test_native_conformance.py checks they exist.
"""Select the native conformance run and verify that it really happened."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterable, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

try:
    from scripts.ci import docs_only
except ModuleNotFoundError:
    sys.path.insert(0, str(ROOT))
    from scripts.ci import docs_only

NOT_SELECTED = "NATIVE_CONFORMANCE_NOT_SELECTED"
INPUT_PREFIXES = (
    "conformance/",
    "crates/",
    "src/mobe/core/engine/",
    "tests/kernel/actors/port/",
)
INPUT_FILES = frozenset(
    {
        ".github/workflows/gate.yml",
        ".github/workflows/nightly-full.yml",
        "docs/design/actor-engine-native-abi-spec-2026-11-01.md",
        "docs/design/actor-engine-native-abi-spec-clarifications-2026-11-03.md",
        "pyproject.toml",
        "scripts/build/build_native_engine.sh",
        "scripts/build/native-engine.epoch",
        "scripts/ci/docs_only.py",
        "scripts/ci/native_conformance.py",
        "scripts/git_environment.py",
        "src/mobe/cli/packaging/native_editable.py",
        "src/mobe/cli/packaging/native_engine.py",
        "src/mobe/gui_build_hook.py",
        "src/mobe/kernel/__init__.py",
        "src/mobe/kernel/interface.py",
        "uv.lock",
    }
)


def engine_inputs(paths: Iterable[str]) -> list[str]:
    """Return the changed paths that can change the native engine's behaviour."""

    return sorted(path for path in paths if path in INPUT_FILES or path.startswith(INPUT_PREFIXES))


def select(root: Path, event: object, event_name: str) -> tuple[bool, str]:
    """Return whether the suite must run, and why."""

    if event_name not in {"pull_request", "merge_group"}:
        return True, f"event {event_name or 'unknown'} always runs"
    try:
        paths = docs_only.event_diff(root, event, event_name).paths
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return True, f"pull request comparison unavailable: {type(error).__name__}"
    changed = engine_inputs(paths)
    if changed:
        return True, f"{len(changed)} engine input(s) changed, first {changed[0]}"
    return False, f"none of {len(paths)} changed path(s) is an engine input"


def scope() -> int:
    """Write ``selected`` for the workflow and print the reason."""

    event: object = None
    try:
        event = json.loads(Path(os.environ.get("GITHUB_EVENT_PATH", "")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        event = None
    selected, reason = select(ROOT, event, os.environ.get("GITHUB_EVENT_NAME", ""))
    print(f"native conformance selected={str(selected).lower()}: {reason}")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as stream:
            stream.write(f"selected={str(selected).lower()}\n")
    return 0


def verdict_problems(path: Path) -> tuple[list[str], str]:
    """Check the suite's own --verdict-json file."""

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return [f"conformance suite left no readable verdict: {type(error).__name__}"], ""
    if not isinstance(data, dict):
        return ["conformance verdict is not an object"], ""
    problems = []
    if data.get("verdict") != "PASS":
        problems.append(f"conformance verdict is {data.get('verdict')!r}, not PASS: {data.get('reasons')}")
    if data.get("backend") != "native":
        problems.append(f"conformance ran backend {data.get('backend')!r}, not native")
    passed = data.get("passed")
    if not isinstance(passed, int) or passed < 1:
        problems.append("conformance suite passed no test")
    return problems, f"conformance verdict={data.get('verdict')} backend={data.get('backend')} passed={passed}"


def port_problems(path: Path) -> tuple[list[str], str]:
    """Check the engine port tests' JUnit file: all ran, none skipped."""

    try:
        cases = list(ElementTree.parse(path).getroot().iter("testcase"))
    except (OSError, ElementTree.ParseError) as error:
        return [f"engine port tests left no readable JUnit: {type(error).__name__}"], ""
    skipped = [case.get("name", "?") for case in cases if case.find("skipped") is not None]
    failed = [
        case.get("name", "?")
        for case in cases
        if case.find("failure") is not None or case.find("error") is not None
    ]
    problems = []
    if not cases:
        problems.append("engine port tests ran no test")
    if skipped:
        problems.append(f"{len(skipped)} engine port test(s) skipped: {', '.join(skipped)}")
    if failed:
        problems.append(f"{len(failed)} engine port test(s) failed: {', '.join(failed)}")
    return problems, f"port tests={len(cases)} skipped={len(skipped)} failed={len(failed)}"


def verify(selected: str, verdict: Path, junit: Path) -> int:
    """Return 0 only for an explicit non-selection or a complete, green run."""

    if selected == "false":
        print(f"{NOT_SELECTED}: the suite did not run; this is not a conformance PASS")
        return 0
    if selected != "true":
        print(f"::error::native conformance scope produced {selected!r}, neither true nor false")
        return 1
    suite, suite_line = verdict_problems(verdict)
    port, port_line = port_problems(junit)
    for line in (suite_line, port_line):
        if line:
            print(line)
    for problem in (*suite, *port):
        print(f"::error::{problem}")
    if suite or port:
        return 1
    print("NATIVE_CONFORMANCE_PASS")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("scope")
    check = commands.add_parser("verify")
    check.add_argument("--selected", required=True)
    check.add_argument("--verdict", type=Path, required=True)
    check.add_argument("--junit", type=Path, required=True)
    options = parser.parse_args(argv)
    if options.command == "scope":
        return scope()
    return verify(options.selected, options.verdict, options.junit)


if __name__ == "__main__":
    raise SystemExit(main())
