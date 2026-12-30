"""The native-load check admits a user skill only inside CODEX_HOME or a planned extra root."""

import pytest

from mobe.core.app.plugins import OPERATOR_SKILL_NAME
from mobe.core.edge.adapters.harness.codex import CodexAgentHomeError, _validate_codex_native_load
from tests.daemon.harnesses.codex.native_home.support import _native_responses


def _with_user_skill(tmp_path, path):
    root, cwd, initialize, config, account, skills = _native_responses(tmp_path)
    skills["data"][0]["skills"] = [{"name": OPERATOR_SKILL_NAME, "path": str(path), "scope": "user"}]
    return dict(initialize=initialize, config_read=config, account_read=account, skills_list=skills,
                native_root=root, cwd=cwd, model_provider="openai")


def test_validation_admits_a_user_skill_only_inside_the_planned_extra_root(tmp_path):
    extra = tmp_path / "generation" / "skills"
    inputs = _with_user_skill(tmp_path, extra / OPERATOR_SKILL_NAME / "SKILL.md")
    evidence = _validate_codex_native_load(**inputs, extra_skill_roots=(extra,))
    assert evidence.user_skills == (OPERATOR_SKILL_NAME,)
    with pytest.raises(CodexAgentHomeError, match="escaped resolved CODEX_HOME"):
        _validate_codex_native_load(**inputs)


def test_validation_still_refuses_user_skills_outside_every_admitted_root(tmp_path):
    inputs = _with_user_skill(tmp_path, tmp_path / "elsewhere" / OPERATOR_SKILL_NAME / "SKILL.md")
    with pytest.raises(CodexAgentHomeError, match="escaped resolved CODEX_HOME"):
        _validate_codex_native_load(**inputs, extra_skill_roots=(tmp_path / "generation" / "skills",))
