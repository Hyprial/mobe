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
* changelog: a user-facing pull request adds a valid fragment under
  docs/changelog/next/; a line under ``## [Next]`` in CHANGELOG.md still counts.
  Fragments are validated by reusing ``problem`` from
  ``scripts/release/changelog_fragments.py`` against the PR head commit already
  fetched by contributing-rules.yml; an empty, heading-bearing or badly named
  fragment does not silence the reminder and is reported with its file and
  reason. User-facing means a product path changed and the title type is
  not one of NOT_USER_FACING. ``Changelog: not-needed: <reason>`` in the body
  silences the missing-entry reminder. The rule itself lives in CONTRIBUTING.md.
* Input is the live pull JSON and its complete file list, both read from the
  API by contributing-rules.yml, so editing the body reruns the reminders.
"""

import argparse
import json
import re
import runpy
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_FRAGMENT_PROBLEM = runpy.run_path(str(ROOT / "scripts" / "release" / "changelog_fragments.py"))["problem"]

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


def _fragment_name(path: str) -> str | None:
    if not path.startswith(FRAGMENTS):
        return None
    name = path[len(FRAGMENTS):]
    if name.startswith(".") or name.lower() == "readme.md":
        return None
    return name


def _read_fragment_contents(root: Path, head_sha: str | None, paths: list[str]) -> dict[str, str]:
    if not head_sha:
        return {}
    contents: dict[str, str] = {}
    for path in sorted(set(paths)):
        if _fragment_name(path) is None:
            continue
        result = subprocess.run(
            ["git", "-C", str(root), "show", f"{head_sha}:{path}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        if result.returncode == 0:
            contents[path] = result.stdout
    return contents


def changelog(
    title: str,
    body: str,
    files: list[str],
    fragment_contents: dict[str, str] | None = None,
) -> list[str]:
    findings: list[str] = []
    valid_fragment = False
    for path in sorted(set(files)):
        name = _fragment_name(path)
        if name is None:
            continue
        text = fragment_contents[path] if fragment_contents is not None and path in fragment_contents else "- entry\n"
        reason = _FRAGMENT_PROBLEM(name, text)
        if reason:
            findings.append(f"变更片段 {path} 无效：{reason}。")
        else:
            valid_fragment = True
    match = TITLE_TYPE.match(title.strip())
    if match and match.group(1).lower() in NOT_USER_FACING:
        return findings
    product = sorted(
        path for path in files if path.startswith(PRODUCT_PATHS) or path in PRODUCT_FILES
    )
    written = "CHANGELOG.md" in files or valid_fragment
    if not product or written or CHANGELOG_OPT_OUT.search(body):
        return findings
    findings.append(
        f"本 PR 改动了产品代码（如 {product[0]}），面向用户的改动请在 "
        "`docs/changelog/next/` 下加一个片段文件并带 PR 号；不面向用户时在正文写 "
        "`Changelog: not-needed: <理由>`。规则见 CONTRIBUTING.md。"
    )
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Remind a pull request about Skill-Impact and CHANGELOG.")
    parser.add_argument("check", choices=("skill-impact", "changelog"))
    parser.add_argument("pr_file", type=Path, help="pull JSON from the GitHub API")
    parser.add_argument("files_file", type=Path, help="pull files JSON list from the GitHub API")
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root for reading PR fragment contents")
    args = parser.parse_args(argv)
    pull = json.loads(args.pr_file.read_text(encoding="utf-8"))
    raw_files = json.loads(args.files_file.read_text(encoding="utf-8"))
    files = [row["filename"] for row in raw_files]
    body = (pull.get("body") or "").replace("\r\n", "\n")
    if args.check == "skill-impact":
        findings = skill_impact(body, files)
    else:
        active_files = [
            row["filename"]
            for row in raw_files
            if row.get("status") != "removed" or not row["filename"].startswith(FRAGMENTS)
        ]
        head_sha = (pull.get("head") or {}).get("sha")
        fragment_contents = _read_fragment_contents(args.root, head_sha, active_files)
        findings = changelog(pull.get("title") or "", body, active_files, fragment_contents)
    for finding in findings:
        print(f"::warning title={args.check}::{finding}")
    if not findings:
        print(f"{args.check}: no reminder")
    return 0


if __name__ == "__main__":
    sys.exit(main())
