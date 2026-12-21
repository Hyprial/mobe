"""The operator skill follows the stored main marker through create and reset (#1530)."""

from __future__ import annotations

from mobe.core.app.plugins import claude_plan, load_manifest, operator_skill_dir, selects_operator_skill
from tests.daemon.application.actors.main_agent.test_reset import app as app, call, reset
from tests.daemon.ipc.owner_topology.support import local_operator_admitted as local_operator_admitted
from tests.support.golden.app import golden_daemon as golden_daemon


def _plans_operator_skill(app, actor):
    selected = selects_operator_skill(app.agents.require(actor))
    plan = claude_plan(load_manifest(app.mobe_home), operator_skill=selected)
    return operator_skill_dir() in plan.skill_dirs


def test_fresh_and_reset_main_agent_both_plan_the_operator_skill(app):
    main = app._ensure_main_agent()
    assert _plans_operator_skill(app, main.actor)
    reset(app, main.actor)
    assert _plans_operator_skill(app, main.actor)


def test_ordinary_agent_does_not_plan_it_before_or_after_reset(app):
    call(app, "agent.create", {"name": "worker"})
    assert not _plans_operator_skill(app, "worker")
    reset(app, "worker")
    assert not _plans_operator_skill(app, "worker")
