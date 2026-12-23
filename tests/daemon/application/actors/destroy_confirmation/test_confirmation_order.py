"""Order guards for the agent.destroy confirmation (#1357).

The snapshot is rechecked before the claim and the destroy marker, a
failure is recorded only for a claimed preview, and a ``BaseException`` that is
not an ``Exception`` reaches the caller unchanged.
When another caller finishes the same preview first, the loser replays that
outcome without a second effect.
"""

from __future__ import annotations

import pytest

from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.destroy_confirmation.test_protocol import (
    _isolated_environment as _isolated_environment,
    app as app,
    call,
)


def test_stale_snapshot_is_rechecked_inside_reservation_before_claim(app, monkeypatch):
    preview = call(app, "agent.destroy.preview", {"name": "worker"})
    registry = app._agent_destroy_previews
    events = []
    original_claim = registry.claim
    original_destroy = app._destroy_agent

    def claim(*args, **kwargs):
        events.append("claim")
        return original_claim(*args, **kwargs)

    def destroy(*args, **kwargs):
        from mobe.core.app.application.model_binding import cleanup
        mark_destroy = cleanup.mark_destroy

        def mark(*args, **kwargs):
            result = mark_destroy(*args, **kwargs)
            events.append("mark")
            return result

        monkeypatch.setattr(cleanup, "mark_destroy", mark)
        return original_destroy(*args, **kwargs)

    def changed_routines(actor):
        events.append("snapshot")
        return [{"name": "changed", "registrationId": "r1"}]

    monkeypatch.setattr(app, "routines_bound_to", changed_routines)
    monkeypatch.setattr(registry, "claim", claim)
    monkeypatch.setattr(app, "_destroy_agent", destroy)
    with pytest.raises(DaemonRequestError, match="Agent deletion did not complete") as error:
        call(app, "agent.destroy", {"operationId": preview["operationId"]})
    assert error.value.code == "PREVIEW_STALE"
    assert events == ["snapshot"]
    assert app.agents.list_destroy_plans() == ()
    assert not registry._records[preview["operationId"]].claimed


def test_failed_before_claim_never_completes_registry(app, monkeypatch):
    preview = call(app, "agent.destroy.preview", {"name": "worker"})
    registry = app._agent_destroy_previews
    completions = []

    def fail(*args, **kwargs):
        raise RuntimeError("failure before claiming")

    def complete(*args):
        completions.append(args)

    monkeypatch.setattr(app, "_destroy_agent", fail)
    monkeypatch.setattr(registry, "complete", complete)
    with pytest.raises(DaemonRequestError) as error:
        call(app, "agent.destroy", {"operationId": preview["operationId"]})
    assert error.value.code == "DAEMON_ERROR"
    assert not completions


@pytest.mark.parametrize("claim", [False, True])
def test_non_exception_base_exception_propagates_unchanged(app, monkeypatch, claim):
    preview = call(app, "agent.destroy.preview", {"name": "worker"})
    abort = BaseException("isolated abort")

    def destroy(name, *, expected_entity_token, before_effect):
        if claim:
            before_effect(app.agents.require(name))
        raise abort

    monkeypatch.setattr(app, "_destroy_agent", destroy)
    with pytest.raises(BaseException) as error:
        call(app, "agent.destroy", {"operationId": preview["operationId"]})
    assert error.value is abort
    record = app._agent_destroy_previews._records[preview["operationId"]]
    assert record.completed is claim
    if claim:
        assert record.result["code"] == "DAEMON_ERROR"


def test_the_loser_of_a_race_replays_the_winner_failure(app, monkeypatch):
    preview = call(app, "agent.destroy.preview", {"name": "worker"})
    params = {"operationId": preview["operationId"]}
    original_destroy = app._destroy_agent
    winner = []
    effects = []

    def stop(*args, **kwargs):
        effects.append("stop")
        raise DaemonRequestError("SUBMIT_OUTCOME_UNKNOWN", "isolated failure")

    def destroy(*args, **kwargs):
        if not winner:
            winner.append(None)
            with pytest.raises(DaemonRequestError) as won:
                call(app, "agent.destroy", params)
            winner[0] = won.value
        return original_destroy(*args, **kwargs)

    monkeypatch.setattr(app, "_stop_agent_runtime", stop)
    monkeypatch.setattr(app, "_destroy_agent", destroy)
    with pytest.raises(DaemonRequestError) as lost:
        call(app, "agent.destroy", params)
    assert winner[0].code == lost.value.code == "SUBMIT_OUTCOME_UNKNOWN"
    assert str(winner[0]) == str(lost.value)
    assert effects == ["stop"]
    assert app.agents.get("worker") is not None


def test_a_claimed_run_that_destroyed_nothing_is_recorded_as_a_failure(app, monkeypatch):
    preview = call(app, "agent.destroy.preview", {"name": "worker"})

    def destroy(name, *, expected_entity_token, before_effect):
        before_effect(app.agents.require(name))
        return {"ok": True, "destroyed": False}

    monkeypatch.setattr(app, "_destroy_agent", destroy)
    for _ in range(2):
        with pytest.raises(DaemonRequestError) as error:
            call(app, "agent.destroy", {"operationId": preview["operationId"]})
        assert error.value.code == "PREVIEW_STALE"
    record = app._agent_destroy_previews._records[preview["operationId"]]
    assert record.completed and record.result["ok"] is False
