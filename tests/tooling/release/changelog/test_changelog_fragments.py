"""Fragments merge into the released section and no entry is lost on the way."""

from pathlib import Path
import subprocess

import pytest

from scripts.release import changelog_fragments as fragments

HEAD = "# Changelog\n\nIntro.\n\n"
NEXT = "## [Next]\n\n### Added\n\n- old add\n\n### Fixed\n\n- old fix\n\n"
PAST = "## [1.0.0] - 2026-01-01\n\n### Fixed\n\n- past\n"


@pytest.fixture
def repo(tmp_path):
    (tmp_path / fragments.FRAGMENTS).mkdir(parents=True)
    (tmp_path / "CHANGELOG.md").write_text(HEAD + NEXT + PAST, encoding="utf-8")
    return tmp_path


def put(repo, name, text):
    (repo / fragments.FRAGMENTS / name).write_text(text, encoding="utf-8")


def run(repo, *args):
    return fragments.main(["--root", str(repo), *args])


def test_assemble_merges_next_and_fragments_and_deletes_them(repo):
    put(repo, "12-b.fixed.md", "- new fix\n  more\n")
    put(repo, "11-a.changed.md", "- new change\n")
    assert run(repo, "assemble", "1.1.0", "--date", "2026-02-03") == 0
    assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == (
        HEAD + "## [1.1.0] - 2026-02-03\n\n### Added\n\n- old add\n\n### Changed\n\n- new change\n\n"
        "### Fixed\n\n- old fix\n- new fix\n  more\n\n" + PAST
    )
    assert not list((repo / fragments.FRAGMENTS).iterdir())


def test_a_second_run_extends_the_same_version(repo):
    assert run(repo, "assemble", "1.1.0", "--date", "2026-02-03") == 0
    put(repo, "late.removed.md", "- late\n")
    assert run(repo, "assemble", "1.1.0", "--date", "2026-02-04") == 0
    text = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    assert text.count("## [1.1.0]") == 1
    assert "- old fix\n\n### Removed\n\n- late\n\n## [1.0.0]" in text


def test_fragments_alone_make_a_section_above_the_last_release(repo):
    (repo / "CHANGELOG.md").write_text(HEAD + PAST, encoding="utf-8")
    put(repo, "a.added.md", "- only\n")
    assert run(repo, "assemble", "1.1.0", "--date", "2026-02-03") == 0
    assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == (
        HEAD + "## [1.1.0] - 2026-02-03\n\n### Added\n\n- only\n\n" + PAST
    )


def test_preview_writes_nothing(repo, capsys):
    put(repo, "a.added.md", "- new add\n")
    assert run(repo, "preview") == 0
    assert "- old add\n- new add" in capsys.readouterr().out
    assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == HEAD + NEXT + PAST
    assert (repo / fragments.FRAGMENTS / "a.added.md").exists()


@pytest.mark.parametrize(("name", "text"), [
    ("a.feature.md", "- x\n"),
    ("a.md", "- x\n"),
    ("a.fixed.md", ""),
    ("a.fixed.md", "- \n"),
    ("a.fixed.md", "- x\n## [9.9.9]\n"),
])
def test_a_bad_fragment_stops_assembly_and_changes_nothing(repo, capsys, name, text):
    put(repo, "good.added.md", "- good\n")
    put(repo, name, text)
    assert run(repo, "assemble", "1.1.0") == 1
    assert name in capsys.readouterr().err
    assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == HEAD + NEXT + PAST
    assert (repo / fragments.FRAGMENTS / "good.added.md").exists()


def test_entries_under_next_beside_the_version_are_refused(repo):
    (repo / "CHANGELOG.md").write_text(HEAD + NEXT + PAST, encoding="utf-8")
    assert run(repo, "assemble", "1.0.0") == 1


def test_remind_names_next_lines_and_bad_fragments_but_never_fails(repo, capsys):
    def git(*args):
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                       check=True, capture_output=True, timeout=30)

    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "base")
    git("tag", "base")
    put(repo, "good.fixed.md", "- fine\n")
    git("add", ".")
    git("commit", "-qm", "good")
    assert run(repo, "remind", "--base", "base") == 0
    assert capsys.readouterr().out == "changelog: no reminder\n"
    put(repo, "bad.md", "- x\n")
    (repo / "CHANGELOG.md").write_text(HEAD + NEXT.replace("- old add", "- old add\n- mine") + PAST, encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "both")
    assert run(repo, "remind", "--base", "base") == 0
    out = capsys.readouterr().out
    assert "[Next] 新增了 1 行" in out and f"{fragments.FRAGMENTS}/bad.md" in out and "good.fixed" not in out


@pytest.mark.parametrize(("name", "text", "expected"), [
    ("Fix_Drafts.FIXED.md", "- x\n", "- x"),
    ("修复.fixed.md", "\ufeff* x\n\n* y\n", "- x\n- y"),
    ("12.fixed.md", "plain text\nsecond line\n", "- plain text\n  second line"),
])
def test_fragments_written_a_little_differently_are_accepted(repo, name, text, expected):
    put(repo, name, text)
    put(repo, "README.md", "# about\n")
    put(repo, ".gitkeep", "")
    assert run(repo, "assemble", "1.1.0", "--date", "2026-02-03") == 0
    assert f"- old fix\n{expected}\n\n" in (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    assert sorted(p.name for p in (repo / fragments.FRAGMENTS).iterdir()) == [".gitkeep", "README.md"]


OLD_CONTENT_CASES = [
    ("dash", "- old dash\n"),
    ("star", "* old star\n"),
    ("plus", "+ old plus\n"),
    ("plain_text", "Plain text entry.\nSecond explanatory line.\n"),
    ("nested_lines", "* old star\n  nested detail\n    deeper line\n"),
    ("empty", ""),
]


@pytest.mark.parametrize(("label", "old_body"), OLD_CONTENT_CASES)
@pytest.mark.parametrize("second_assemble", [False, True], ids=["normal_section", "existing_version"])
def test_merge_preserves_every_non_empty_line_of_existing_kind_content(label, old_body, second_assemble):
    section_head = "## [1.1.0] - 2026-02-03" if second_assemble else "## [Next]"
    target_head = "## [1.1.0] - 2026-02-04" if second_assemble else "## [1.1.0] - 2026-02-03"
    old_section = f"{section_head}\n\n### Fixed\n\n{old_body}\n" if old_body else f"{section_head}\n\n### Fixed\n\n"
    changelog = HEAD + old_section + PAST
    new_bullet = f"- added for {label}"

    whole, merged = fragments.merge(changelog, [(Path("x.fixed.md"), "Fixed", new_bullet)], target_head)

    old_non_empty = [line for line in old_body.splitlines() if line.strip()]
    merged_lines = merged.splitlines()
    for line in old_non_empty:
        assert line in merged_lines, f"lost line {line!r} in:\n{merged}"
    assert new_bullet in merged_lines
    if not old_body:
        assert f"### Fixed\n\n{new_bullet}\n\n" in merged
    else:
        assert f"{old_body.rstrip()}\n{new_bullet}\n\n" in merged
    assert PAST.strip() in whole


def test_next_bullets_recognizes_dash_star_and_plus_bullets(repo, capsys):
    sample = (
        HEAD
        + "## [Next]\n\n### Fixed\n\n- dash bullet\n* star bullet\n+ plus bullet\n\n"
        + PAST
    )
    assert fragments.next_bullets(sample) == {"- dash bullet", "* star bullet", "+ plus bullet"}

    def git(*args):
        subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
            check=True,
            capture_output=True,
            timeout=30,
        )

    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "base")
    git("tag", "base")
    (repo / "CHANGELOG.md").write_text(
        HEAD + NEXT.replace("- old fix", "- old fix\n* added star\n+ added plus") + PAST,
        encoding="utf-8",
    )
    git("add", ".")
    git("commit", "-qm", "star-and-plus")
    assert run(repo, "remind", "--base", "base") == 0
    assert "[Next] 新增了 2 行" in capsys.readouterr().out
