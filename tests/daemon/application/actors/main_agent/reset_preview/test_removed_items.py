"""The reset preview names what a reset removes: custom tool rules and extra members.

Tool permission rules belong to the harness that is cleared.  A Claude member
chosen after the reset launches with the default rules, so a stricter custom
``deny`` is gone: the preview lists it, and lists it first.  Rules the daemon
seeded itself are not custom.  Extra harness members are named.
"""

from __future__ import annotations

import shutil

import pytest

from mobe.core.app.composition.cells.reconcile import member_launch_policy
from mobe.core.runtime.harness.turn_delivery.channel.templates import load_worker_channel_template
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.application.actors.main_agent.test_reset import (
    call,
    reset,
)
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
    application,
)

ALLOW, DENY = (list(rules) for rules in load_worker_channel_template("managed-worker").member_rules())
STRICTER = [*DENY, "Bash(rm:*)"]


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    yield application(tmp_path)


def effective(app, name="worker"):
    launch = member_launch_policy(app, HarnessLaunchSpec(harness="claude", name=name, headless=True))
    return dict(launch.launch_options)


def start_claude(app, name="worker"):
    assert call(app, "agent.start", {"name": name, "harness": "claude"})["ok"] is True


def arrange(app, rules, *, extra=()):
    """Give the worker's own Claude member *rules* and add *extra* harness members."""

    ref = app.agents.require("worker").uri
    cell = call(app, "agent.cell.get", {"name": "worker"})["cell"]
    call(app, "agent.cell.update", {
        "name": "worker", "expectedRevision": cell["revision"],
        "members": [{"ref": ref, "role": "harness"}, *({"ref": name, "role": "harness"} for name in extra)],
        "params": {**cell["params"], "cell.entry": ref, "cell.members": {
            ref: {"kind": "claude", **rules}, **{name: {"kind": "codex"} for name in extra},
        }},
    })


def test_claude_chosen_after_a_reset_runs_with_the_default_rules(app):
    start_claude(app)
    assert effective(app) == {"allowedTools": ALLOW, "disallowedTools": DENY}
    arrange(app, {"allow": ALLOW, "deny": STRICTER})
    assert effective(app)["disallowedTools"] == STRICTER
    reset(app, "worker")
    start_claude(app)
    assert effective(app) == {"allowedTools": ALLOW, "disallowedTools": DENY}


@pytest.mark.parametrize(("rules", "listed"), [
    ({"allow": ALLOW, "deny": STRICTER}, ["customDeny"]),
    ({"allow": ["Read"], "deny": STRICTER}, ["customDeny", "customAllow"]),
    ({"allow": ["Read"], "deny": DENY}, ["customAllow"]),
    ({"deny": ["Bash(rm:*)"]}, ["customDeny"]),
    ({"allow": ALLOW, "deny": DENY}, []),
    ({"allow": list(reversed(ALLOW)), "deny": list(reversed(DENY))}, []),
], ids=["deny", "both", "allow", "deny-only", "seeded", "seeded-reordered"])
def test_custom_tool_rules_lead_the_cleared_list(app, rules, listed):
    call(app, "agent.create", {"name": "worker"})
    arrange(app, rules)
    preview, result = reset(app, "worker")
    assert preview["clears"][:len(listed) + 1] == [*listed, "harness"]
    assert result["cleared"] == preview["clears"]


def test_an_agent_without_rules_lists_none(app):
    call(app, "agent.create", {"name": "worker"})
    preview, _ = reset(app, "worker")
    assert preview["clears"][0] == "harness" and not {"customDeny", "customAllow"} & set(preview["clears"])
    assert preview["removedMembers"] == []


def test_extra_harness_members_are_named(app):
    call(app, "agent.create", {"name": "worker"})
    arrange(app, {"allow": ALLOW, "deny": DENY}, extra=("worker-codex", "worker-pi"))
    preview, result = reset(app, "worker")
    assert preview["removedMembers"] == result["removedMembers"] == ["worker-codex", "worker-pi"]
