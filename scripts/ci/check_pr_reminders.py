"""Remind a pull request about the Skill-Impact line and the changelog entry.

Decision (owner, 2026-12-20, relayed by t1rd; decisions.md d-pr-reminders):
* Both are reminders, not gates. Every run exits 0 unless its own input cannot
  be read; a finding is printed as a GitHub ``::warning`` annotation, so the
  pull request shows it and contributing-rules stays green. Turning one into a
  gate is a separate owner decision.
* skill-impact: a pull request that changes the operator CLI or a skill
  (``src/mobe/cli/``, ``skills/``, ``src/mobe/skills/``) should carry exactly
  one of ``Skill-Impact: updated`` or ``Skill-Impact: not-needed: <reason>``.
  A malformed Skill-Impact line is reported for any pull request.
* changelog: a user-facing pull request adds a fragment under
  docs/changelog/next/; a line under ``## [Next]`` in CHANGELOG.md still counts. User-facing means a product path changed and the title type is
  not one of NOT_USER_FACING. ``Changelog: not-needed: <reason>`` in the body
  silences the reminder. The rule itself lives in CONTRIBUTING.md.
* Input is the live pull JSON and its complete file list, both read from the
  API by contributing-rules.yml, so editing the body reruns the reminders.
"""

import argparse
import json
import re
import sys
from pathlib import Path

SKILL_PATHS = ("src/mobe/cli/", "skills/", "src/mobe/skills/")
SKILL_LINE = re.compile(r"^ {0,3}Skill-Impact\s*:(.*)$", re.IGNORECASE | re.MULTILINE)
SKILL_VALID = re.compile(r"^ (?:updated|not-needed: \S.*)$")
PRODUCT_PATHS = ("src/mobe/", "gui/src/", "clients/", "sidecar/")
PRODUCT_FILES = ("install.sh", "install.ps1")
FRAGMENTS = "docs/changelog/next/"
NOT_USER_FACING = {"docs", "test", "ci", "refactor", "chore", "design", "build", "style"}
TITLE_TYPE = re.compile(r"^([a-z-]+)(?:\([^)]*\))?!?:", re.IGNORECASE)
CHANGELOG_OPT_OUT = re.compile(r"^ {0,3}Changelog: not-needed: \S", re.MULTILINE)


def skill_impact(body: str, files: list[str]) -> list[str]:
    lines = [match.group(1).rstrip() for match in SKILL_LINE.finditer(body)]
    bad = [line for line in lines if not SKILL_VALID.match(line)]
    if bad:
        return [
            "Skill-Impact 行格式不对：只接受 `Skill-Impact: updated` 或 "
            "`Skill-Impact: not-needed: <理由>`。"
        ]
    touched = sorted({path for path in files if path.startswith(SKILL_PATHS)})
    if touched and len(lines) != 1:
        return [
            f"本 PR 改动了 CLI 或 skill（如 {touched[0]}），请在正文写一行 "
            "`Skill-Impact: updated` 或 `Skill-Impact: not-needed: <理由>`。"
        ]
    return []


def changelog(title: str, body: str, files: list[str]) -> list[str]:
    match = TITLE_TYPE.match(title.strip())
    if match and match.group(1).lower() in NOT_USER_FACING:
        return []
    product = sorted(
        path for path in files if path.startswith(PRODUCT_PATHS) or path in PRODUCT_FILES
    )
    written = "CHANGELOG.md" in files or any(path.startswith(FRAGMENTS) for path in files)
    if not product or written or CHANGELOG_OPT_OUT.search(body):
        return []
    return [
        f"本 PR 改动了产品代码（如 {product[0]}），面向用户的改动请在 "
        "`docs/changelog/next/` 下加一个片段文件并带 PR 号；不面向用户时在正文写 "
        "`Changelog: not-needed: <理由>`。规则见 CONTRIBUTING.md。"
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Remind a pull request about Skill-Impact and CHANGELOG.")
    parser.add_argument("check", choices=("skill-impact", "changelog"))
    parser.add_argument("pr_file", type=Path, help="pull JSON from the GitHub API")
    parser.add_argument("files_file", type=Path, help="pull files JSON list from the GitHub API")
    args = parser.parse_args(argv)
    pull = json.loads(args.pr_file.read_text(encoding="utf-8"))
    files = [row["filename"] for row in json.loads(args.files_file.read_text(encoding="utf-8"))]
    body = (pull.get("body") or "").replace("\r\n", "\n")
    if args.check == "skill-impact":
        findings = skill_impact(body, files)
    else:
        findings = changelog(pull.get("title") or "", body, files)
    for finding in findings:
        print(f"::warning title={args.check}::{finding}")
    if not findings:
        print(f"{args.check}: no reminder")
    return 0


if __name__ == "__main__":
    sys.exit(main())
