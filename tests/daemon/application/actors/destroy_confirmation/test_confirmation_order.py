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


def test_destroy_stops_when_every_routine_result_read_fails(app, monkeypatch):
    from types import SimpleNamespace

    from mobe.error.routine import RoutinePortError
    from mobe.kernel import PortAdmission

    reads, errors, attempts = [], [], []

    def wait(operation_id, *, timeout):
        assert len(reads) < 2, "routine result reads did not stop"
        reads.append((operation_id, timeout))
        error = RoutinePortError("ROUTINE_UNAVAILABLE", f"closing during {operation_id}")
        errors.append(error)
        raise error

    def begin_remove(*, operation_id, **kwargs):
        attempts.append(operation_id)
        return PortAdmission.ACCEPTED

    with monkeypatch.context() as fault:
        fault.setattr(app, "routines_bound_to_agent", lambda _agent: [{"name": "bound", "registrationId": "reg"}])
        fault.setattr(app, "_routine_coordinator", SimpleNamespace(wait=wait, begin_remove=begin_remove))
        with pytest.raises(RoutinePortError) as failed:
            app._destroy_agent("worker")
    stable, fresh = reads
    assert stable[1] == 0.0 and fresh[1] > 0.0
    assert fresh[0] != stable[0] and attempts == [fresh[0]]
    assert failed.value is errors[-1]
    plan, _ = app.agents.find_destroy_plan("worker")
    assert plan.last_error == "Deletion stopped at step 2"


def test_orderly_stop_leaves_deletion_eligible_for_startup(tmp_path, app, monkeypatch):
    from tests.identity.agents.home.roots.lifecycle.support import _application, _close_application

    def interrupted(*args, **kwargs):
        app.stop_event.set()
        raise RuntimeError("orderly shutdown during deletion")

    with monkeypatch.context() as patch:
        patch.setattr(app, "_stop_agent_runtime", interrupted)
        with pytest.raises(RuntimeError, match="orderly shutdown"):
            app._destroy_agent("worker")
    _close_application(app)
    reopened = _application(tmp_path)
    plan, _ = reopened.agents.find_destroy_plan("worker")
    assert (plan.step, plan.last_error) == ("1", None)
    stop_runtime = reopened._stop_agent_runtime
    attempts = []

    def continuing(*args, **kwargs):
        saved, _ = reopened.agents.find_destroy_plan("worker")
        attempts.append(saved.last_error)
        return stop_runtime(*args, **kwargs)

    monkeypatch.setattr(reopened, "_stop_agent_runtime", continuing)
    reopened._open_gate_then_restore(lambda _callback, _phase: None)
    assert attempts == ["Automatic continuation interrupted"]
    assert reopened.agents.current("worker") is None
    assert reopened.agents.find_destroy_plan("worker") is None


def test_destroy_preserves_original_error_when_failure_recording_fails(app, monkeypatch):
    error = RuntimeError("original operation failure")
    record = app.agents.record_destroy_step
    attempted = []

    def fail(*args, **kwargs):
        raise error

    def record_step(plan, *, step, last_error):
        if last_error is not None:
            attempted.append(last_error)
            raise OSError("cannot persist failure reason")
        return record(plan, step=step, last_error=last_error)

    monkeypatch.setattr(app, "_stop_agent_runtime", fail)
    monkeypatch.setattr(app.agents, "record_destroy_step", record_step)
    with pytest.raises(RuntimeError) as failed:
        app._destroy_agent("worker")
    assert failed.value is error
    assert attempted == ["Deletion stopped at step 1"]
    assert app.agents.find_destroy_plan("worker") is not None
