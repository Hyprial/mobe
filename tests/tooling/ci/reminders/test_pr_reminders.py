"""Skill-Impact and CHANGELOG reminders: warnings only, never a red check."""

import json

import pytest

from scripts.ci import check_pr_reminders as reminders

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
