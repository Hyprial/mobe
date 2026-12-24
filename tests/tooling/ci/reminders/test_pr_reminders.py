"""Skill-Impact and CHANGELOG reminders: warnings only, never a red check."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ci import check_pr_reminders as reminders
from scripts.release import changelog_fragments as fragments

CLI = ["src/mobe/cli/commands/agent.py"]
GUI = ["gui/src/features/chat/index.ts"]


@pytest.mark.parametrize(
    ("body", "files", "warned"),
    [
        ("", CLI, True),
        ("Skill-Impact: updated", CLI, False),
        ("Skill-Impact: not-needed: wording only", CLI, False),
        ("Skill-Impact: updated: reason", CLI, True),
        ("Skill-Impact: updated: reason", ["docs/a.md"], True),
        ("Skill-Impact: updated\nSkill-Impact: updated", CLI, True),
        ("", ["skills/mobe/SKILL.md"], True),
        ("", ["src/mobe/core/app/x.py"], False),
    ],
)
def test_skill_impact(body, files, warned):
    assert bool(reminders.skill_impact(body, files)) is warned


@pytest.mark.parametrize(
    ("title", "body", "files", "warned"),
    [
        ("fix(gui): keep drafts", "", GUI, True),
        ("feat: add pairing", "", ["install.sh"], True),
        ("fix(gui): keep drafts", "", [*GUI, "CHANGELOG.md"], False),
        ("fix(gui): keep drafts", "", [*GUI, "docs/changelog/next/1-a.fixed.md"], False),
        ("fix(gui): keep drafts", "", [*GUI, "docs/changelog/README.md"], True),
        ("fix(gui): keep drafts", "Changelog: not-needed: internal only", GUI, False),
        ("refactor: move ports", "", ["src/mobe/core/x.py"], False),
        ("test: tighten", "", ["src/mobe/core/x.py"], False),
        ("fix: docs typo", "", ["docs/guides/a.md"], False),
        ("Agent user delivery", "", GUI, True),
    ],
)
def test_changelog(title, body, files, warned):
    assert bool(reminders.changelog(title, body, files)) is warned


def test_main_always_exits_zero_and_prints_a_warning(tmp_path, capsys):
    pull = tmp_path / "pr.json"
    files = tmp_path / "files.json"
    pull.write_text(json.dumps({"title": "fix(gui): x", "body": None}), encoding="utf-8")
    files.write_text(json.dumps([{"filename": GUI[0]}]), encoding="utf-8")
    assert reminders.main(["changelog", str(pull), str(files)]) == 0
    assert capsys.readouterr().out.startswith("::warning title=changelog::")
    assert reminders.main(["skill-impact", str(pull), str(files)]) == 0
    assert capsys.readouterr().out == "skill-impact: no reminder\n"


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("docs/changelog/next/bad.md", "- fixed (#1)\n"),
        ("docs/changelog/next/1-a.feature.md", "- fixed (#1)\n"),
        ("docs/changelog/next/sub/1-a.fixed.md", "- fixed (#1)\n"),
        ("docs/changelog/next/1-a.fixed.md", ""),
        ("docs/changelog/next/1-a.fixed.md", "- \n"),
        ("docs/changelog/next/1-a.fixed.md", "- fixed (#1)\n## [9.9.9]\n"),
    ],
)
def test_bad_or_empty_fragment_keeps_changelog_reminder_with_file_and_reason(path, content):
    name = path[len("docs/changelog/next/"):]
    expected_reason = fragments.problem(name, content)
    assert expected_reason is not None

    findings = reminders.changelog("fix(gui): keep drafts", "", [*GUI, path], {path: content})

    assert findings
    joined = "\n".join(findings)
    assert path in joined
    assert expected_reason in joined
    assert "本 PR 改动了产品代码" in joined


def test_readme_or_dotfile_under_fragments_does_not_silence_changelog_reminder():
    for ignored in ("docs/changelog/next/README.md", "docs/changelog/next/.gitkeep"):
        findings = reminders.changelog("fix(gui): keep drafts", "", [*GUI, ignored], {ignored: ""})
        assert len(findings) == 1
        assert "本 PR 改动了产品代码" in findings[0]


def test_bad_fragment_still_warns_on_non_user_facing_pr():
    path = "docs/changelog/next/bad.md"
    findings = reminders.changelog("docs: tidy", "", ["docs/a.md", path], {path: "- note\n"})
    assert len(findings) == 1
    assert path in findings[0]
    assert fragments.problem("bad.md", "- note\n") in findings[0]


def test_main_reads_fragment_contents_from_git_head_and_runs_standalone(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout.strip()

    git("init", "-q")
    frag_dir = repo / "docs" / "changelog" / "next"
    frag_dir.mkdir(parents=True)
    (frag_dir / "old.fixed.md").write_text("- old (#1)\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "base")

    (frag_dir / "old.fixed.md").unlink()
    (frag_dir / "empty.fixed.md").write_text("   \n", encoding="utf-8")
    (frag_dir / "bad.md").write_text("- x\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "bad-fragments")
    bad_head = git("rev-parse", "HEAD")

    pull = tmp_path / "pr.json"
    files = tmp_path / "files.json"
    pull.write_text(json.dumps({"title": "fix(gui): keep drafts", "body": "", "head": {"sha": bad_head}}), encoding="utf-8")
    files.write_text(
        json.dumps([
            {"filename": GUI[0], "status": "modified"},
            {"filename": "docs/changelog/next/old.fixed.md", "status": "removed"},
            {"filename": "docs/changelog/next/empty.fixed.md", "status": "added"},
            {"filename": "docs/changelog/next/bad.md", "status": "added"},
        ]),
        encoding="utf-8",
    )

    script = Path(__file__).resolve().parents[4] / "scripts" / "ci" / "check_pr_reminders.py"
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc = subprocess.run(
        [sys.executable, str(script), "changelog", str(pull), str(files), "--root", str(repo)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert "docs/changelog/next/empty.fixed.md" in proc.stdout
    assert "the file has no entry" in proc.stdout
    assert "docs/changelog/next/bad.md" in proc.stdout
    assert "name must be <name>.<added|changed|fixed|removed>.md" in proc.stdout
    assert "old.fixed.md" not in proc.stdout
    assert "::warning title=changelog::" in proc.stdout

    (frag_dir / "empty.fixed.md").write_text("- fixed (#2)\n", encoding="utf-8")
    (frag_dir / "bad.md").unlink()
    git("add", "-A")
    git("commit", "-qm", "good-fragment")
    good_head = git("rev-parse", "HEAD")
    pull.write_text(json.dumps({"title": "fix(gui): keep drafts", "body": "", "head": {"sha": good_head}}), encoding="utf-8")
    files.write_text(
        json.dumps([
            {"filename": GUI[0], "status": "modified"},
            {"filename": "docs/changelog/next/empty.fixed.md", "status": "added"},
        ]),
        encoding="utf-8",
    )
    ok_proc = subprocess.run(
        [sys.executable, str(script), "changelog", str(pull), str(files), "--root", str(repo)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=30,
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    assert ok_proc.stdout == "changelog: no reminder\n"
