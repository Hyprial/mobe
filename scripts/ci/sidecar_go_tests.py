#!/usr/bin/env python3
# Decision record (file header; no inline comments by repository rule):
# - Issue #1843: CI previously ran only ``go test ./mobile/...`` in
#   mobile-guard.yml, leaving sidecar/mobe-tailcat/internal/ Go tests unrun on
#   every pull request so ``gate`` stayed green when membership or protocol
#   tests broke.
# - The merge gate accepts no skipped job (Invariant 6) and carries no trigger
#   path filter (Invariants 3 and 4), so ``sidecar-go`` always starts inside
#   gate.yml and this script selects its steps from the pull request diff using
#   docs_only.pull_request_diff, mirroring scripts/ci/native_conformance.py.
# - ``scope`` fails open to work, never to silence: a push, an unknown event or
#   an unverifiable comparison selects the run. Only a verified pull request
#   diff without a sidecar or contract input prints SIDECAR_GO_TESTS_NOT_SELECTED.
# - ``verify`` runs unconditionally so a missing or malformed scope output
#   cannot silently skip the Go tests and produce a green job.
"""Select the sidecar Go test run in gate.yml and verify that it really happened."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

try:
    from scripts.ci import docs_only
except ModuleNotFoundError:
    sys.path.insert(0, str(ROOT))
    from scripts.ci import docs_only

NOT_SELECTED = "SIDECAR_GO_TESTS_NOT_SELECTED"
INPUT_PREFIXES = (
    "sidecar/mobe-tailcat/",
    "contract/sidecar-tailcat/",
)
INPUT_FILES = frozenset(
    {
        ".github/workflows/gate.yml",
        "scripts/ci/docs_only.py",
        "scripts/ci/sidecar_go_tests.py",
        "scripts/git_environment.py",
    }
)
MEMBERSHIP_SUFFIX = "/sidecar/mobe-tailcat/internal/membership"
MEMBERSHIP_SUBPACKAGE_SEGMENT = "/sidecar/mobe-tailcat/internal/membership/"
PROTO_SUFFIX = "/sidecar/mobe-tailcat/internal/proto"


def sidecar_inputs(paths: Iterable[str]) -> list[str]:
    """Return the changed paths that require running the sidecar Go tests."""

    return sorted(path for path in paths if path in INPUT_FILES or path.startswith(INPUT_PREFIXES))


def select(root: Path, event: object, event_name: str) -> tuple[bool, str]:
    """Return whether the sidecar Go tests must run, and why."""

    if event_name != "pull_request":
        return True, f"event {event_name or 'unknown'} always runs"
    try:
        paths = docs_only.pull_request_diff(root, event, event_name).paths
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return True, f"pull request comparison unavailable: {type(error).__name__}"
    changed = sidecar_inputs(paths)
    if changed:
        return True, f"{len(changed)} sidecar/contract input(s) changed, first {changed[0]}"
    return False, f"none of {len(paths)} changed path(s) is a sidecar or contract input"


def scope() -> int:
    """Write ``selected`` for the workflow and print the reason."""

    event: object = None
    try:
        event = json.loads(Path(os.environ.get("GITHUB_EVENT_PATH", "")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        event = None
    selected, reason = select(ROOT, event, os.environ.get("GITHUB_EVENT_NAME", ""))
    print(f"sidecar Go tests selected={str(selected).lower()}: {reason}")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as stream:
            stream.write(f"selected={str(selected).lower()}\n")
    return 0


def output_problems(path: Path) -> tuple[list[str], str]:
    """Check the captured ``go test`` output: expected packages passed, none failed."""

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        return [f"sidecar Go tests left no readable Go test output: {type(error).__name__}"], ""

    passed: set[str] = set()
    failed: list[str] = []
    no_tests: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(("FAIL\t", "FAIL ")):
            failed.append(line)
        elif line.startswith(("?\t", "? ")):
            no_tests.append(line)
        elif line.startswith(("ok\t", "ok ")):
            if "[no tests to run]" in line:
                no_tests.append(line)
            else:
                parts = line.split()
                if len(parts) >= 2:
                    passed.add(parts[1])

    problems: list[str] = []
    if not passed:
        problems.append("sidecar Go tests recorded no passing Go test packages")
    if failed:
        problems.append(f"sidecar Go tests reported failure: {', '.join(failed)}")
    if no_tests:
        problems.append(f"sidecar Go tests reported package(s) without executed tests: {', '.join(no_tests)}")
    if passed:
        if not any(pkg.endswith(MEMBERSHIP_SUFFIX) for pkg in passed):
            problems.append(f"missing passing result for *{MEMBERSHIP_SUFFIX}")
        if not any(MEMBERSHIP_SUBPACKAGE_SEGMENT in pkg for pkg in passed):
            problems.append(f"missing passing subpackage result under *{MEMBERSHIP_SUBPACKAGE_SEGMENT}")
        if not any(pkg.endswith(PROTO_SUFFIX) for pkg in passed):
            problems.append(f"missing passing result for *{PROTO_SUFFIX}")
    return problems, f"sidecar Go packages passed={len(passed)} failed={len(failed)}"


def verify(selected: str, output: Path) -> int:
    """Return 0 only for an explicit non-selection or a complete, green run."""

    if selected == "false":
        print(f"{NOT_SELECTED}: the sidecar Go tests did not run; this is not a sidecar Go PASS")
        return 0
    if selected != "true":
        print(f"::error::sidecar Go scope produced {selected!r}, neither true nor false")
        return 1
    problems, summary = output_problems(output)
    if summary:
        print(summary)
    for problem in problems:
        print(f"::error::{problem}")
    if problems:
        return 1
    print("SIDECAR_GO_TESTS_PASS")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("scope")
    check = commands.add_parser("verify")
    check.add_argument("--selected", required=True)
    check.add_argument("--output", type=Path, required=True)
    options = parser.parse_args(argv)
    if options.command == "scope":
        return scope()
    return verify(options.selected, options.output)


if __name__ == "__main__":
    raise SystemExit(main())
