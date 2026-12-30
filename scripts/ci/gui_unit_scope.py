#!/usr/bin/env python3
# Decision record (file header; no inline comments by repository rule):
# - The gate accepts no skipped job, so gui-unit always starts and this script
#   selects its steps (#2104). ``scope`` decides, ``verify`` proves.
# - scope fails open to work, never to silence: a push, an unknown event or a
#   comparison that cannot be verified selects the run. Only a verified pull
#   request diff without a gui-unit input reports GUI_UNIT_NOT_SELECTED, which
#   means "did not run" and is not a test PASS.
# - verify accepts only two pairs. selected=false with no "passed" output: the
#   steps were not allowed to run. selected=true with passed=true: the last
#   step ran, and an earlier step cannot have failed or been skipped without
#   the job stopping, because every selected step carries the same condition.
#   Anything else means the decision and the steps disagree, and fails.
# - The pull request diff is docs_only.pull_request_diff, the reader the pytest
#   selector and native-conformance use, so all three classify the same
#   two-parent merge.
# - The inputs are what the job reads: gui/, contract/, src/mobe/, crates/,
#   scripts/ci/, tests/support/ (the popover test runs modules from it), the
#   Python environment and the native build, and two native shell files that
#   gui/tests/app/shell-relaunch.test.ts reads. A new input of a step must be
#   added here; the test checks each path exists.
"""Select the gui-unit run and verify that the last selected step ran."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

try:
    from scripts.ci import docs_only
except ModuleNotFoundError:
    sys.path.insert(0, str(ROOT))
    from scripts.ci import docs_only

NOT_SELECTED = "GUI_UNIT_NOT_SELECTED"
PASSED = "GUI_UNIT_PASS"
MAX_LISTED_INPUTS = 20
INPUT_PREFIXES = (
    "contract/",
    "crates/",
    "gui/",
    "scripts/ci/",
    "src/mobe/",
    "tests/support/",
)
INPUT_FILES = frozenset(
    {
        ".github/workflows/gate.yml",
        "clients/native/src-tauri/src/external-links.js",
        "clients/native/src-tauri/ui/index.html",
        "pyproject.toml",
        "scripts/build/build_native_engine.sh",
        "scripts/build/native-engine.epoch",
        "scripts/git_environment.py",
        "tests/fixtures/user_cell/uc01/owner-agent.sql",
        "uv.lock",
    }
)


def is_input(path: str) -> bool:
    """Return whether a changed path is something this job reads or runs."""

    return path in INPUT_FILES or path.startswith(INPUT_PREFIXES)


def select(root: Path, event: object, event_name: str) -> tuple[bool, str]:
    """Return whether the suite must run, and why."""

    if event_name not in {"pull_request", "merge_group"}:
        return True, f"event {event_name or 'unknown'} always runs"
    try:
        paths = docs_only.event_diff(root, event, event_name).paths
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return True, f"pull request comparison unavailable: {type(error).__name__}"
    changed = sorted(path for path in paths if is_input(path))
    if not changed:
        return False, f"none of {len(paths)} changed path(s) is a gui-unit input"
    listed = ", ".join(changed[:MAX_LISTED_INPUTS])
    more = "" if len(changed) <= MAX_LISTED_INPUTS else f" and {len(changed) - MAX_LISTED_INPUTS} more"
    return True, f"{len(changed)} of {len(paths)} changed path(s) are gui-unit inputs: {listed}{more}"


def scope() -> int:
    """Write ``selected`` for the workflow and print the reason."""

    event: object = None
    try:
        event = json.loads(Path(os.environ.get("GITHUB_EVENT_PATH", "")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        event = None
    selected, reason = select(ROOT, event, os.environ.get("GITHUB_EVENT_NAME", ""))
    print(f"gui-unit selected={str(selected).lower()}: {reason}")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as stream:
            stream.write(f"selected={str(selected).lower()}\n")
    return 0


def verify(selected: str, passed: str) -> int:
    """Return 0 only for an explicit non-selection or a run that reached its last step."""

    if (selected, passed) == ("false", ""):
        print(f"{NOT_SELECTED}: the GUI unit suite did not run; this is not a test PASS")
        return 0
    if (selected, passed) == ("true", "true"):
        print(PASSED)
        return 0
    if selected not in ("true", "false"):
        print(f"::error::gui-unit scope produced {selected!r}, neither true nor false")
    else:
        print(f"::error::gui-unit scope selected={selected!r} but the last step reported passed={passed!r}")
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("scope")
    check = commands.add_parser("verify")
    check.add_argument("--selected", required=True)
    check.add_argument("--passed", required=True)
    options = parser.parse_args(argv)
    if options.command == "scope":
        return scope()
    return verify(options.selected, options.passed)


if __name__ == "__main__":
    raise SystemExit(main())
