"""``agent.reset`` returns an Agent to the harness-less create state (#1518)."""

from __future__ import annotations

import pytest

from mobe.kernel import DaemonRequestError
from tests.daemon.acceptance.acceptance_support import boot_like_services
from tests.daemon.agent_directory.support import directory
from tests.support.golden.app import golden_daemon as golden_daemon


@pytest.fixture
def app(golden_daemon, monkeypatch):
    daemon, _ = boot_like_services(golden_daemon(bound_owner=True, id_form=True), monkeypatch)
    return daemon.app


def call(app, method, params):
    return app.handle(method, params, _trusted_message_origin="ipc")


def row(app, actor):
    [found] = [item for item in call(app, "agent.list", {})["agents"] if item["actor"] == actor]
    return found


def configured(app, name):
    call(app, "agent.create", {"name": name})
    call(app, "agent.rename", {"name": name, "displayName": "helper"})
    agent = app.agents.require(name)
    app.agents.save(agent.__class__(
        **{**{field: getattr(agent, field) for field in agent.__dataclass_fields__},
           "cwd": "/elsewhere", "provider": "anthropic", "model": "sonnet",
           "harness_args": {"claude": ("--verbose",)}, "preferred_harness": "claude",
           "last_harness": "claude", "last_session_id": "s-1",
           "capabilities": {"harness": "claude", "tier": "mid", "note": "kept"}},
    ))
    cell = call(app, "agent.cell.get", {"name": name})["cell"]
    ref = cell["members"][0]["ref"]
    call(app, "agent.cell.update", {
        "name": name, "expectedRevision": cell["revision"],
        "members": [{"ref": ref, "role": "harness"}, {"ref": name + "-codex", "role": "harness"}],
        "params": {"cell.entry": ref, "responsibility": "Writes notes.",
                   "cell.members": {ref: {"kind": "claude", "model": "sonnet"},
                                    name + "-codex": {"kind": "codex"}}},
    })
    return app.agents.require(name)


def reset(app, name):
    preview = call(app, "agent.reset.preview", {"name": name})
    return preview, call(app, "agent.reset", {"operationId": preview["operationId"]})


def test_reset_clears_harness_settings_and_keeps_identity(app, monkeypatch):
    before = configured(app, "worker")
    stops, cleared = [], []
    original = app._stop_agent_runtime
    monkeypatch.setattr(app, "_stop_agent_runtime",
                        lambda actor, keep: stops.append(actor) or original(actor, keep=keep))
    store = app.desired_state.model_binding_store
    clear = store.clear_agent_bindings
    monkeypatch.setattr(store, "clear_agent_bindings",
                        lambda agent_id: cleared.append(agent_id) or clear(agent_id), raising=False)
    preview, result = reset(app, "worker")
    assert preview["main"] is False and preview["running"] is False
    assert result["reset"] is True and stops == ["worker"] and set(cleared) == {before.agent_id}
    after = app.agents.require("worker")
    assert (after.uri, after.agent_id, after.entity_token) == (before.uri, before.agent_id, before.entity_token)
    assert after.display_name == "helper"
    assert (after.provider, after.model, after.preferred_harness, after.last_harness,
            after.last_session_id, dict(after.harness_args)) == (None, None, None, None, None, {})
    assert dict(after.capabilities) == {"note": "kept"}
    assert after.cwd == app.agents.resolve_workspace_path("worker")
    cell = call(app, "agent.cell.get", {"name": "worker"})["cell"]
    assert cell["members"] == [{"ref": before.uri, "role": "harness"}]
    assert cell["params"] == {"agent.device": before.machine, "responsibility": "Writes notes."}
    assert row(app, "worker")["preferredHarness"] is None


def test_reset_keeps_the_main_marker(app):
    main = app._ensure_main_agent()
    preview, result = reset(app, main.actor)
    assert preview["main"] is True and result["main"] is True
    assert row(app, main.actor)["main"] is True


def test_reset_reports_the_display_name_and_keeps_main_only_on_the_main_agent(app):
    configured(app, "worker")
    call(app, "agent.create", {"name": "unnamed"})
    main = app._ensure_main_agent()
    call(app, "agent.rename", {"name": main.actor, "displayName": "My-Mobe"})
    for actor, display, marked in (("worker", "helper", False), ("unnamed", None, False),
                                   (main.actor, "My-Mobe", True)):
        preview, result = reset(app, actor)
        assert (preview["agent"], preview["displayName"]) == (actor, display)
        assert (result["agent"], result["displayName"]) == (actor, display)
        assert ("main" in preview["keeps"], "main" in result["kept"]) == (marked, marked)
        assert preview["keeps"] == result["kept"]
        assert "displayName" in preview["keeps"]


def test_execute_replays_and_a_changed_incarnation_is_stale(app):
    configured(app, "worker")
    preview = call(app, "agent.reset.preview", {"name": "worker"})
    params = {"operationId": preview["operationId"]}
    first = call(app, "agent.reset", params)
    assert call(app, "agent.reset", params) == first
    again = call(app, "agent.reset.preview", {"name": "worker"})
    app._agent_registry.rotate_secret_authority("worker")
    with pytest.raises(DaemonRequestError) as caught:
        call(app, "agent.reset", {"operationId": again["operationId"]})
    assert caught.value.code == "PREVIEW_STALE"


def test_reset_needs_a_preview(app):
    configured(app, "worker")
    with pytest.raises(DaemonRequestError) as caught:
        call(app, "agent.reset", {"name": "worker"})
    assert caught.value.code == "INVALID_ARGUMENT"
    assert app.agents.require("worker").preferred_harness == "claude"


def revisions_after_steps(app, monkeypatch):
    """Let the revision worker run after each reset step and record the revision it left."""

    agents, domain, seen = app.agents, app._agent_session_domains.agent, []

    def then_flush(owner, name):
        step = getattr(owner, name)

        def stepped(*args, **kwargs):
            result = step(*args, **kwargs)
            assert app._agent_directory.flush()
            seen.append(app._agent_directory.revision)
            return result

        monkeypatch.setattr(owner, name, stepped)

    then_flush(app, "_stop_agent_runtime")
    then_flush(app, "_reset_agent_cell")
    then_flush(agents, "save")
    then_flush(domain, "resolve_workspace_path")
    return seen


def test_one_reset_sends_exactly_one_agents_frame_and_a_replay_none(app, monkeypatch):
    configured(app, "helper")
    with directory(app) as frames:
        preview = call(app, "agent.reset.preview", {"name": "helper"})
        assert frames.count() == 0
        during, start = revisions_after_steps(app, monkeypatch), app._agent_directory.revision
        first = call(app, "agent.reset", {"operationId": preview["operationId"]})
        assert first["reset"] is True
        assert set(during) == {start} and len(during) == 4
        assert frames.count() == 1
        assert call(app, "agent.reset", {"operationId": preview["operationId"]}) == first
        assert frames.count() == 0


def test_a_reset_that_fails_midway_sends_exactly_one_agents_frame(app, monkeypatch):
    configured(app, "helper")
    agents = app.agents
    save = agents.save

    def save_then_fail(agent):
        save(agent)
        raise OSError("registry unavailable")

    monkeypatch.setattr(agents, "save", save_then_fail)
    with directory(app) as frames:
        preview = call(app, "agent.reset.preview", {"name": "helper"})
        assert frames.count() == 0
        during, start = revisions_after_steps(app, monkeypatch), app._agent_directory.revision
        with pytest.raises(Exception):
            call(app, "agent.reset", {"operationId": preview["operationId"]})
        assert app.agents.require("helper").model is None
        assert set(during) == {start} and len(during) == 3
        assert frames.count() == 1
