"""The reset preview names what a reset removes: custom tool rules and extra members.

Tool permission rules belong to the harness that is cleared.  A Claude member
chosen after the reset launches with the default rules, so a stricter custom
``deny`` is gone: the preview lists it, and lists it first.  Rules the daemon
seeded itself are not custom.  Extra harness members are named.  The seeded
``deny`` rules do not apply to the main Agent (#1652), so having or lacking
them is no custom rule there.
"""

from __future__ import annotations

import shutil

import pytest

from mobe.core.app.composition.cells.reconcile import member_launch_policy
from mobe.core.runtime.harness.turn_delivery.channel.templates import load_worker_channel_template
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.daemon.application.actors.main_agent.test_reset import (
    call,
    reset,
)
from tests.daemon.application.actors.model_binding.test_destroy import prepare as prepare_binding
from tests.support.members.model_binding import configure_cells, save_agent_model
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
    application,
)
from tests.support.runtime._tmp import short_tmp_path as short_tmp_path

ALLOW, DENY = (list(rules) for rules in load_worker_channel_template("managed-worker").member_rules())
STRICTER = [*DENY, "Bash(rm:*)"]
LATE_STALE = (
    "The reset did not finish because the Agent changed since the preview. "
    "The Agent may have been stopped. Run the preview again."
)


@pytest.fixture
def app(tmp_path_factory, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    app = application(tmp_path_factory.mktemp("hc"))
    assert configure_cells(app, monkeypatch) is not None
    yield app


def effective(app, name="worker"):
    launch = member_launch_policy(app, HarnessLaunchSpec(harness="claude", name=name, headless=True))
    return dict(launch.launch_options)


def start_claude(app, name="worker"):
    save_agent_model(app, name, "claude")
    assert call(app, "agent.start", {"name": name, "harness": "claude"})["ok"] is True


def arrange(app, rules, *, extra=()):
    """Give the worker's own Claude member *rules* and add *extra* harness members."""

    ref = app.agents.require("worker").uri
    cell = call(app, "agent.cell.get", {"name": "worker"})["cell"]
    model = cell["params"].get("cell.members", {}).get(ref, {}).get("model")
    intent = {"kind": "claude", **({"model": model} if model is not None else {})}
    call(app, "agent.cell.update", {
        "name": "worker", "expectedRevision": cell["revision"],
        "members": [{"ref": ref, "role": "harness"}, *({"ref": name, "role": "harness"} for name in extra)],
        "params": {**cell["params"], "cell.entry": ref, "cell.members": {
            ref: {**intent, **rules},
            **{name: {"kind": "codex"} for name in extra},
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


def mark_main(app, name="worker"):
    agent = app.agents.require(name)
    app.agents.mark_main(agent.actor, expected_entity_token=agent.entity_token)


@pytest.mark.parametrize(("deny", "listed"), [
    (DENY, []), (DENY[:1], []), ([], []), (STRICTER, ["customDeny"]), (["Bash(rm:*)"], ["customDeny"]),
], ids=["seeded", "some-seeded", "none", "stricter", "own-only"])
def test_the_main_agent_lists_only_deny_rules_that_applied(app, deny, listed):
    call(app, "agent.create", {"name": "worker"})
    mark_main(app)
    arrange(app, {"allow": ALLOW, "deny": deny})
    preview, result = reset(app, "worker")
    assert preview["main"] is True
    assert preview["clears"][:len(listed) + 1] == [*listed, "harness"]
    assert result["cleared"] == preview["clears"]


def test_an_ordinary_agent_lists_a_loosened_deny(app):
    call(app, "agent.create", {"name": "worker"})
    arrange(app, {"allow": ALLOW, "deny": DENY[:1]})
    assert reset(app, "worker")[0]["clears"][0] == "customDeny"


def test_the_main_agent_has_no_deny_rule_after_a_reset(app):
    start_claude(app)
    mark_main(app)
    arrange(app, {"allow": ALLOW, "deny": STRICTER})
    assert effective(app)["disallowedTools"] == ["Bash(rm:*)"]
    reset(app, "worker")
    start_claude(app)
    assert effective(app) == {"allowedTools": ALLOW}


@pytest.mark.parametrize(("rules", "extra", "listed"), [
    ({"allow": ALLOW, "deny": STRICTER}, (), "customDeny"),
    ({"allow": ALLOW, "deny": DENY}, ("worker-codex",), "worker-codex"),
], ids=["deny", "member"])
def test_a_removal_the_preview_did_not_show_needs_a_new_preview(app, rules, extra, listed):
    call(app, "agent.create", {"name": "worker"})
    arrange(app, {"allow": ALLOW, "deny": DENY})
    params = {"operationId": call(app, "agent.reset.preview", {"name": "worker"})["operationId"]}
    arrange(app, rules, extra=extra)
    before = call(app, "agent.cell.get", {"name": "worker"})["cell"]
    with pytest.raises(DaemonRequestError) as caught:
        call(app, "agent.reset", params)
    assert caught.value.code == "PREVIEW_STALE"
    assert call(app, "agent.cell.get", {"name": "worker"})["cell"] == before
    preview, result = reset(app, "worker")
    assert listed in [*preview["clears"], *preview["removedMembers"]]
    assert result["cleared"] == preview["clears"] and result["removedMembers"] == preview["removedMembers"]


@pytest.mark.parametrize(("rules", "extra"), [
    ({"allow": ALLOW, "deny": STRICTER}, ()),
    ({"allow": ALLOW, "deny": DENY}, ("worker-codex",)),
], ids=["deny", "member"])
def test_a_removal_added_during_stop_needs_a_new_preview(app, monkeypatch, rules, extra):
    start_claude(app)
    arrange(app, {"allow": ALLOW, "deny": DENY})
    agent = app.agents.require("worker")
    store = app.desired_state.model_binding_store
    pending = prepare_binding(app, agent)
    store.finalize(agent.agent_id, agent.uri, "op-1", pending.request_digest, 0)
    binding = store.status(agent.agent_id, agent.uri).binding
    assert binding is not None
    preview = call(app, "agent.reset.preview", {"name": "worker"})
    stop = app._stop_agent_runtime
    edited_cells = []

    def stop_and_edit(actor, *, keep):
        stopped = stop(actor, keep=keep)
        assert stopped == ["claude:worker"]
        arrange(app, rules, extra=extra)
        edited_cells.append(call(app, "agent.cell.get", {"name": "worker"})["cell"])
        return stopped

    monkeypatch.setattr(app, "_stop_agent_runtime", stop_and_edit)
    params = {"operationId": preview["operationId"]}
    for _ in range(2):
        with pytest.raises(DaemonRequestError) as caught:
            call(app, "agent.reset", params)
        assert caught.value.code == "PREVIEW_STALE"
        assert str(caught.value) == LATE_STALE
    assert edited_cells == [call(app, "agent.cell.get", {"name": "worker"})["cell"]]
    assert store.status(agent.agent_id, agent.uri).binding == binding


def test_a_refused_binding_cleanup_leaves_the_cell_untouched(app):
    call(app, "agent.create", {"name": "worker"})
    arrange(app, {"allow": ALLOW, "deny": STRICTER}, extra=("worker-codex",))
    agent = app.agents.require("worker")
    store = app.desired_state.model_binding_store
    marker = store.mark_cleanup(agent.agent_id, agent.entity_token, "interrupted-destroy")
    before = call(app, "agent.cell.get", {"name": "worker"})["cell"]

    with pytest.raises(DaemonRequestError) as caught:
        reset(app, "worker")

    assert caught.value.code == "DAEMON_ERROR"
    assert "revision-mismatch" in str(caught.value.__cause__)
    assert call(app, "agent.cell.get", {"name": "worker"})["cell"] == before
    assert store.status(agent.agent_id, agent.uri).cleanup == marker


@pytest.mark.parametrize("edit_at", ["binding-clear", "cell-write"])
def test_a_member_added_after_the_last_comparison_is_not_removed(app, monkeypatch, edit_at):
    call(app, "agent.create", {"name": "worker"})
    rules = {"allow": ALLOW, "deny": DENY}
    arrange(app, rules)
    agent = app.agents.require("worker")
    preview = call(app, "agent.reset.preview", {"name": "worker"})
    params = {"operationId": preview["operationId"]}
    store = app.desired_state.model_binding_store
    clear = store.clear_agent_bindings
    write = app.agent_cell_update
    edited = []

    def add_member():
        cell = call(app, "agent.cell.get", {"name": "worker"})["cell"]
        details = {**cell["params"].get("cell.members", {}), "worker-codex": {"kind": "codex"}}
        write({"name": agent.actor, "expectedRevision": cell["revision"],
               "members": [*cell["members"], {"ref": "worker-codex", "role": "harness"}],
               "params": {**cell["params"], "cell.members": details}}, trusted_message_origin="ipc")
        edited.append(call(app, "agent.cell.get", {"name": "worker"})["cell"])

    def clear_then_edit(agent_id):
        cleared = clear(agent_id)
        add_member()
        return cleared

    def edit_then_write(update, *, trusted_message_origin):
        add_member()
        return write(update, trusted_message_origin=trusted_message_origin)

    if edit_at == "binding-clear":
        monkeypatch.setattr(store, "clear_agent_bindings", clear_then_edit)
    else:
        monkeypatch.setattr(app, "agent_cell_update", edit_then_write)

    for _ in range(2):
        with pytest.raises(DaemonRequestError) as caught:
            call(app, "agent.reset", params)
        assert caught.value.code == "PREVIEW_STALE"
        assert str(caught.value) == LATE_STALE
    assert edited == [call(app, "agent.cell.get", {"name": "worker"})["cell"]]
    assert {"ref": "worker-codex", "role": "harness"} in edited[0]["members"]


@pytest.mark.parametrize(("code", "data"), [
    ("INVALID_ARGUMENT", {"expected": 1}),
    ("ORG_SOURCE_UNREACHABLE", {"expected": 1, "current": 2}),
])
def test_other_cell_write_errors_keep_their_code(app, monkeypatch, code, data):
    call(app, "agent.create", {"name": "worker"})
    arrange(app, {"allow": ALLOW, "deny": DENY})

    def refuse_write(*args, **kwargs):
        raise DaemonRequestError(code, "cell write refused", data=data)

    monkeypatch.setattr(app, "agent_cell_update", refuse_write)
    agent = app.agents.require("worker")
    preview = call(app, "agent.reset.preview", {"name": "worker"})
    removed = {"cleared": preview["clears"], "members": preview["removedMembers"]}
    with pytest.raises(DaemonRequestError) as caught:
        app._reset_agent_cell(agent, removed)
    assert caught.value.code == code
    assert caught.value.data == data


def test_a_late_stale_message_does_not_claim_an_offline_agent_was_stopped(app, monkeypatch):
    call(app, "agent.create", {"name": "worker"})
    preview = call(app, "agent.reset.preview", {"name": "worker"})
    assert preview["running"] is False
    stop = app._stop_agent_runtime

    def stop_and_edit(actor, *, keep):
        stopped = stop(actor, keep=keep)
        assert stopped == []
        arrange(app, {"allow": ALLOW, "deny": STRICTER})
        return stopped

    monkeypatch.setattr(app, "_stop_agent_runtime", stop_and_edit)
    with pytest.raises(DaemonRequestError) as caught:
        call(app, "agent.reset", {"operationId": preview["operationId"]})
    assert caught.value.code == "PREVIEW_STALE"
    assert str(caught.value) == LATE_STALE


def test_reset_keeps_a_responsibility_edit_during_stop(app, monkeypatch):
    start_claude(app)
    arrange(app, {"allow": ALLOW, "deny": STRICTER}, extra=("worker-codex",))
    stop = app._stop_agent_runtime

    def stop_and_edit(actor, *, keep):
        stopped = stop(actor, keep=keep)
        cell = call(app, "agent.cell.get", {"name": "worker"})["cell"]
        call(app, "agent.cell.update", {
            "name": "worker", "expectedRevision": cell["revision"],
            "params": {**cell["params"], "responsibility": "Reviews notes."},
        })
        return stopped

    monkeypatch.setattr(app, "_stop_agent_runtime", stop_and_edit)
    preview, result = reset(app, "worker")
    assert result["reset"] is True and result["stopped"] == ["claude:worker"]
    assert result["cleared"] == preview["clears"]
    assert result["removedMembers"] == preview["removedMembers"] == ["worker-codex"]
    cell = call(app, "agent.cell.get", {"name": "worker"})["cell"]
    assert cell["params"] == {
        "agent.device": app.agents.require("worker").machine,
        "responsibility": "Reviews notes.",
    }
    assert cell["members"] == [{"ref": preview["actor"], "role": "harness"}]


def test_seeded_rules_added_after_the_preview_do_not_make_it_stale(app):
    call(app, "agent.create", {"name": "worker"})
    params = {"operationId": call(app, "agent.reset.preview", {"name": "worker"})["operationId"]}
    arrange(app, {"allow": ALLOW, "deny": DENY})
    assert call(app, "agent.reset", params)["reset"] is True
