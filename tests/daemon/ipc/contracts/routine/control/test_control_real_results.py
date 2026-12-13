"""Real B4 routine control producers through declaration validation."""

from __future__ import annotations

import threading
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring.routine_coordinator import RoutineCoordinatorAdapter
from mobe.core.app.daemon_wiring.routine_service import RoutineServiceAdapter
from mobe.core.domain.pac.graphs.authority import PacGraphTimeout
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.identity import PAC_GRAPH_NOT_OWNER, PacError
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.biz.routines.teleport.support import produced_source_yaml
from tests.daemon.ipc.contracts.routine.control.support import ProxyApp
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
    _scheduled_routine,
    address,
    application,
    enable_routine_coordinator,
    enable_routines,
)


def _app(tmp_path: Path, *, coordinator: bool = False):
    app = application(tmp_path)
    enable_routines(app, tmp_path)
    if coordinator:
        enable_routine_coordinator(app, tmp_path)
    app.agents.create("foo")
    return app


def test_real_legacy_add_set_update_and_remove_results(tmp_path: Path) -> None:
    app = _app(tmp_path)
    text = _scheduled_routine("duty", address(app, "foo"))

    added = METHOD_REGISTRY.invoke(
        app, "routine.add", {"yaml": text, "actor": "user:op"}
    )
    changed = METHOD_REGISTRY.invoke(
        app,
        "routine.set",
        {
            "name": "duty",
            "yaml": _scheduled_routine(
                "duty", address(app, "foo"), interval="30m", task="updated"
            ),
            "actor": "user:op",
        },
    )
    exported = app._routine_service.export(name="duty")
    removed = METHOD_REGISTRY.invoke(
        app, "routine.remove", {"name": "duty", "actor": "user:op"}
    )

    assert added == {
        "name": "duty",
        "enabled": True,
        "intervalSeconds": 900.0,
        "nextDueMs": added["nextDueMs"],
    }
    assert isinstance(added["nextDueMs"], int)
    assert changed == {"name": "duty", "enabled": True}
    assert "task: updated" in exported["yaml"]
    assert "interval: 30m" in exported["yaml"]
    assert removed == {"name": "duty", "removed": True}


def test_real_coordinator_add_wait_conflict_and_remove_absent_variant(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path, coordinator=True)
    actor = address(app, "foo")
    text = _scheduled_routine("duty", actor)

    added = METHOD_REGISTRY.invoke(
        app,
        "routine.add",
        {"yaml": text, "actor": "user:op", "operationId": "add-duty"},
    )
    with pytest.raises(DaemonRequestError) as conflict:
        METHOD_REGISTRY.invoke(
            app,
            "routine.add",
            {
                "yaml": _scheduled_routine("duty", actor, task="different"),
                "actor": "user:op",
                "operationId": "add-duty",
            },
        )
    removed = METHOD_REGISTRY.invoke(
        app,
        "routine.remove",
        {"name": "duty", "actor": "user:op", "operationId": "remove-duty"},
    )
    absent = METHOD_REGISTRY.invoke(
        app,
        "routine.remove",
        {"name": "duty", "actor": "user:op", "operationId": "remove-absent"},
    )

    assert added["name"] == "duty"
    assert added["enabled"] is True
    assert conflict.value.code == "ROUTINE_OPERATION_CONFLICT"
    assert removed == {"name": "duty", "removed": True}
    assert absent == {"removed": False}


@pytest.mark.parametrize(
    "variant", ["borrowed-scheduled", "owned-scheduled", "owned-source"]
)
def test_recovered_add_accepts_the_persisted_status_projection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variant: str
) -> None:
    app = _app(tmp_path, coordinator=True)
    routine_port = app._routine_service
    coordinator_port = app._routine_coordinator
    assert isinstance(routine_port, RoutineServiceAdapter)
    assert isinstance(coordinator_port, RoutineCoordinatorAdapter)
    service = routine_port.service
    actor = address(app, "foo")
    text = _scheduled_routine("duty", actor)
    operation_id = "recover-add-duty"
    detail = {"actor": actor, "producerExtension": {"receipt": [True, None]}}
    if variant == "owned-scheduled":
        text = (
            text.replace("actor:", "produces:", 1)
            + "launch: {harness: codex, model: fixture}\n"
        )
        monkeypatch.setattr(
            coordinator_port.coordinator, "ensure_coordinator", lambda _row: detail
        )
    elif variant == "owned-source":
        text = produced_source_yaml("duty", produces=actor, escalate_to="user:op")
    service.add(
        yaml_text=text,
        owner="user:op",
        enabled=False,
        registration_id=sha256(operation_id.encode()).hexdigest()[:32],
    )
    service._projection.put_in_flight(
        routine="duty",
        task_uuid="task-1",
        run_id="graph-1",
        target=actor,
        started_at_ms=1,
    )
    service._projection.apply(
        schedule_events=(("duty", 1, "skipped", 1, "cycle-busy", 2),)
    )
    reserved = service.status(name="duty")
    expected = {**reserved, "enabled": True}
    if variant == "owned-scheduled":
        expected["coordinator"] = detail
    assert reserved["enabled"] is False
    assert not {"intervalSeconds", "coordinator"} & reserved.keys()
    assert reserved["actorOwnership"] == (
        "borrowed" if variant == "borrowed-scheduled" else "routine"
    )
    assert (
        reserved["overlap"]
        == reserved["missedPeriods"]
        == (None if variant == "owned-source" else "skip")
    )
    assert (reserved["launch"] is None) == (variant == "borrowed-scheduled")
    assert reserved["inFlight"] == [
        {"taskUuid": "task-1", "runId": "graph-1", "target": actor}
    ]
    assert reserved["scheduleEvents"] == [
        {
            "routine": "duty",
            "slot_ms": 1,
            "disposition": "skipped",
            "count": 1,
            "reason": "cycle-busy",
            "recorded_at_ms": 2,
        }
    ]
    params = {"yaml": text, "actor": "user:op", "operationId": operation_id}

    assert app.handle("routine.add", params) == expected
    assert coordinator_port.close()
    enable_routine_coordinator(app, tmp_path)
    assert app.handle("routine.add", params) == expected
    assert service.status(name="duty")["enabled"] is True

    marker = "injected-recovered-routine-result-marker"
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            ProxyApp(result={**expected, "unexpected": marker}), "routine.add", params
        )
    assert caught.value.code == ipc_errors.DAEMON_ERROR
    assert marker not in str(caught.value)


def _legacy_remove_app(service: Any, authority: Any = None) -> DaemonApplication:
    app = object.__new__(DaemonApplication)
    app.owner = "op"
    app._workflow_caller = lambda _params: "user:op"
    app._routine_service = service
    app._routine_coordinator = None
    app._transport = None
    app._routine_legacy_lock = threading.RLock()
    app._pac_graph_authority = authority
    app._retire_routine_coordinator = lambda _row: None
    return app


def test_real_remove_reserves_pauses_and_deletes_without_cancelling_success() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    routine = {"owner": "user:op", "enabled": True, "inFlight": []}

    def record(name: str, result: Any = None):
        def call(**kwargs: Any):
            calls.append((name, kwargs))
            return result

        return call

    service = SimpleNamespace(
        reserve_remove=record("reserve", dict(routine)),
        pause=record("pause", {"name": "duty", "enabled": False}),
        remove=record("remove", {"name": "duty", "removed": True}),
        cancel_remove=record("cancel"),
    )

    result = METHOD_REGISTRY.invoke(
        _legacy_remove_app(service), "routine.remove", {"name": "duty"}
    )

    assert result == {"name": "duty", "removed": True}
    assert [name for name, _kwargs in calls] == ["reserve", "pause", "remove"]
    reservation = calls[0][1]["reservation_id"]
    assert calls[0][1] == {
        "name": "duty",
        "reservation_id": reservation,
        "enforce_last": True,
    }
    assert calls[2][1] == {"name": "duty", "reservation_id": reservation}


@pytest.mark.parametrize(
    "failure",
    [PacError(PAC_GRAPH_NOT_OWNER, "not the graph owner"), PacGraphTimeout("close-1")],
    ids=["not-owner", "unsettled"],
)
def test_real_remove_close_failure_preserves_raw_error_and_cancels_reservation(
    failure: PacError,
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    routine = {
        "owner": "user:op",
        "enabled": False,
        "inFlight": [{"runId": "graph-1"}],
    }

    def record(name: str, result: Any = None):
        def call(**kwargs: Any):
            calls.append((name, kwargs))
            return result

        return call

    service = SimpleNamespace(
        reserve_remove=record("reserve", dict(routine)),
        remove=record("remove", {"name": "duty", "removed": True}),
        cancel_remove=record("cancel"),
    )
    authority = SimpleNamespace(
        close_graph=lambda _graph_id, actor: (_ for _ in ()).throw(failure)
    )

    with pytest.raises(PacError) as caught:
        METHOD_REGISTRY.invoke(
            _legacy_remove_app(service, authority),
            "routine.remove",
            {"name": "duty"},
        )

    assert caught.value is failure
    assert [name for name, _kwargs in calls] == ["reserve", "cancel"]
    assert calls[0][1]["reservation_id"] == calls[1][1]["reservation_id"]
    assert calls[1][1]["name"] == "duty"
