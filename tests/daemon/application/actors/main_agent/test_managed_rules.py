"""The main Agent's managed Claude launch carries no deny rules (#1652).

The registrar seeds the ``managed-worker`` rules into every claude member's
cell document.  The launch derives the main Agent's exemption from the
registry marker, so a document seeded before the change, or before the Agent
was marked, needs no rewrite.  Ordinary Agents keep the template rules.
"""

from __future__ import annotations

import shutil

import pytest

from mobe.core.app.composition.cells.reconcile import AppLocalMemberFacts, member_launch_policy
from mobe.core.app.composition.cells import cell_runtime
from mobe.core.domain.cells.reconcile.effects import resolve_member_desired_spec
from mobe.core.domain.cells.structure import parse_structure
from mobe.core.runtime.harness.turn_delivery.channel.templates import load_worker_channel_template
from tests.daemon.application.actors.main_agent.test_reset import reset
from tests.support.members.model_binding import configure_cells, save_agent_model
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
    application,
)
from tests.support.runtime._tmp import short_tmp_path as short_tmp_path

ALLOW = [*load_worker_channel_template("managed-worker").bridge_tools(), "Bash(mobe:*)"]
DENY = [
    "Bash(mobe agent destroy:*)", "Bash(mobe daemon:*)", "Bash(mobe init:*)", "Bash(mobe org fs:*)",
]
ORDINARY = {"allowedTools": ALLOW, "disallowedTools": DENY}
MAIN = {"allowedTools": ALLOW}


@pytest.fixture
def app(tmp_path_factory, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name, **_: f"/usr/bin/{name}")
    app = application(tmp_path_factory.mktemp("hc"))
    assert configure_cells(app, monkeypatch) is not None
    return app


def _main(app):
    assert app.handle("agent.create", {"name": "mobe"})["ok"] is True
    agent = app.agents.require("mobe")
    return app.agents.mark_main(agent.actor, expected_entity_token=agent.entity_token)


def _start(app, name):
    save_agent_model(app, name, "claude")
    assert app.handle("agent.start", {"name": name, "harness": "claude"})["ok"] is True


def _member(app, name):
    agent = app.agents.require(name)
    structure = parse_structure(cell_runtime(app).lookup(agent.cell_id))
    [member] = [item for item in structure.members if item.name == str(agent.uri)]
    return agent, member


def _launch_options(app, name):
    [spec] = [item for item in app.desired_state.load().harnesses if item.name == name]
    return dict(member_launch_policy(app, spec).launch_options)


def _reconciled_options(app, name):
    agent, member = _member(app, name)
    facts = AppLocalMemberFacts(app).facts_for(agent.agent_id, member.name)
    spec, problem = resolve_member_desired_spec(agent.agent_id, member, facts)
    assert problem is None
    return dict(spec.policy.launch_options())


def _add_deny(app, name, rule):
    agent, member = _member(app, name)
    runtime = cell_runtime(app)
    cell = runtime.lookup(agent.cell_id)
    members = dict(cell.param("cell.members"))
    members[member.name] = {**members[member.name], "deny": [*member.deny, rule]}
    params = {key: cell.param(key) for key in cell.params}
    runtime.update(cell.cell_id, params={**params, "cell.members": members}, expect_revision=cell.revision)


def test_main_agent_launches_without_the_deny_rules_and_so_does_reconcile(app):
    main = _main(app)
    _start(app, main.actor)
    assert _launch_options(app, main.actor) == MAIN
    assert _reconciled_options(app, main.actor) == MAIN


def test_ordinary_agent_keeps_the_template_rules_exactly(app):
    _main(app)
    _start(app, "worker")
    assert _launch_options(app, "worker") == ORDINARY
    assert _reconciled_options(app, "worker") == ORDINARY


def test_reset_keeps_each_agent_on_its_own_rules(app):
    main = _main(app)
    for name, expected in ((main.actor, MAIN), ("worker", ORDINARY)):
        _start(app, name)
        reset(app, name)
        _start(app, name)
        assert _launch_options(app, name) == expected
        assert _reconciled_options(app, name) == expected


def test_a_rule_the_user_added_still_applies_to_the_main_agent(app):
    main = _main(app)
    _start(app, main.actor)
    _add_deny(app, main.actor, "Bash(rm:*)")
    expected = {**MAIN, "disallowedTools": ["Bash(rm:*)"]}
    assert _launch_options(app, main.actor) == expected
    assert _reconciled_options(app, main.actor) == expected
