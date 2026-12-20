"""The main Agent's operator skill: packaged lookup and per-harness plan selection."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from mobe.core.app import plugins
from mobe.core.app.plugins import (
    OPERATOR_SKILL_NAME,
    builtin_skill_dirs,
    claude_plan,
    codex_plan,
    load_manifest,
    materialize_codex_skill_root,
    operator_skill_dir,
    pi_plan,
    selects_operator_skill,
)

ROOT = Path(__file__).resolve().parents[3]


def _fake_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: str) -> Path:
    base = tmp_path / layout
    package = base / ("src/mobe" if layout == "checkout" else "mobe")
    module = package / "core" / "app" / "plugins.py"
    module.parent.mkdir(parents=True)
    module.touch()
    monkeypatch.setattr(plugins, "__file__", str(module))
    return package


def _skill(directory: Path) -> Path:
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text("---\nname: mobe\n---\n", encoding="utf-8")
    return directory


def test_wheel_force_includes_the_single_source_skill_where_lookup_expects_it() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    force = config["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert force["skills/mobe"] == f"mobe/skills/{OPERATOR_SKILL_NAME}"
    assert not (ROOT / "src/mobe/skills" / OPERATOR_SKILL_NAME).exists()
    assert (ROOT / "skills" / OPERATOR_SKILL_NAME / "SKILL.md").is_file()


def test_installed_layout_lookup_finds_the_packaged_skill(tmp_path, monkeypatch) -> None:
    package = _fake_package(tmp_path, monkeypatch, "site-packages")
    expected = _skill(package / "skills" / OPERATOR_SKILL_NAME)
    assert operator_skill_dir() == expected.resolve()
    assert (operator_skill_dir() / "SKILL.md").is_file()


def test_checkout_layout_lookup_uses_the_repository_source(tmp_path, monkeypatch) -> None:
    package = _fake_package(tmp_path, monkeypatch, "checkout")
    (package.parents[1] / "pyproject.toml").write_text("", encoding="utf-8")
    expected = _skill(package.parents[1] / "skills" / OPERATOR_SKILL_NAME)
    assert operator_skill_dir() == expected.resolve()


def test_real_checkout_resolves_the_root_skill() -> None:
    assert operator_skill_dir() == (ROOT / "skills" / OPERATOR_SKILL_NAME).resolve()


def test_missing_operator_skill_refuses_loudly(tmp_path, monkeypatch) -> None:
    _fake_package(tmp_path, monkeypatch, "site-packages")
    with pytest.raises(FileNotFoundError, match=r"mobe/SKILL\.md"):
        operator_skill_dir()


def test_main_agent_plans_carry_the_operator_skill_for_every_harness(tmp_path) -> None:
    manifest = load_manifest(tmp_path)
    operator = operator_skill_dir()
    assert claude_plan(manifest, operator_skill=True).skill_dirs == (*builtin_skill_dirs(), operator)
    assert pi_plan(manifest, operator_skill=True).skill_dirs == (*builtin_skill_dirs(), operator)
    codex = codex_plan(manifest, operator_skill=True)
    assert codex.skill_dirs == (operator,)
    assert codex.skipped == ()


def test_ordinary_agent_plans_do_not_carry_the_operator_skill(tmp_path) -> None:
    manifest = load_manifest(tmp_path)
    assert claude_plan(manifest).skill_dirs == builtin_skill_dirs()
    assert pi_plan(manifest).skill_dirs == builtin_skill_dirs()
    assert codex_plan(manifest).skill_dirs == ()


class _Record:
    def __init__(self, is_main: bool) -> None:
        self.is_main = is_main


def test_selection_is_derived_from_the_main_marker_only() -> None:
    assert selects_operator_skill(_Record(True)) is True
    assert selects_operator_skill(_Record(False)) is False
    assert selects_operator_skill(None) is False


def test_codex_skill_root_holds_only_the_planned_skills(tmp_path) -> None:
    root = materialize_codex_skill_root((operator_skill_dir(),), tmp_path / "generation" / "skills")
    assert root == tmp_path / "generation" / "skills"
    assert sorted(path.name for path in root.iterdir()) == [OPERATOR_SKILL_NAME]
    source = operator_skill_dir()
    for path in source.rglob("*"):
        if path.is_file():
            copied = root / OPERATOR_SKILL_NAME / path.relative_to(source)
            assert copied.read_bytes() == path.read_bytes()
    (root / OPERATOR_SKILL_NAME / "stale.md").write_text("old", encoding="utf-8")
    materialize_codex_skill_root((source,), root)
    assert not (root / OPERATOR_SKILL_NAME / "stale.md").exists()
