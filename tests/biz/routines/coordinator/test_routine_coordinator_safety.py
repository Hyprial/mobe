from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest

from mobe.kernel import PortAdmission, ipc_errors
from mobe.core.app.application import DaemonApplication, DaemonRequestError
from mobe.core.app.composition.cells.member_rows.rows import CellReconcileStartBarrier
from mobe.core.domain.pac.routine.execution.coordinator import RoutineCoordinator, remove_command
from mobe.core.domain.pac.routine.execution.registry import RoutinePacEffect, RoutineRegistry
from mobe.core.domain.pac.routine.execution.registry.core import _RegistryCore
from mobe.core.domain.pac.routine.execution.service import RoutineFacade, RoutineService, RoutineServiceError
from mobe.core.domain.pac.routine.storage.store import RoutineCycleRow, RoutineRow, RoutineSnapshot, RoutineStore
from mobe.core.domain.pac.routine.templates import render_template
from tests.support.pac import TIER_LAUNCHES, load_authored_routine


class _RoutineList:
    def list(self):
        return {
            "routines": [
                {"name": "bad", "produces": "agent:owner:old-node:bad"},
                {"name": "good", "produces": "agent:owner:new-node:good"},
            ]
        }


def test_startup_isolates_bad_routine_and_reconciles_sibling() -> None:
    app = object.__new__(DaemonApplication)
    app._routine_service = _RoutineList()
    reported: list[dict[str, str]] = []
    app._routine_service.report_fault = lambda **fault: reported.append(fault) or True
    calls: list[str] = []
    logs: list[tuple[str, dict[str, object]]] = []

    specs = ()
    app.desired_state = SimpleNamespace(load=lambda: SimpleNamespace(harnesses=specs, adapters=()))

    def ensure(routine, *, recovering, specs, adapters):
        assert specs == ()
        assert adapters == ()
        assert recovering is True
        calls.append(routine["name"])
        if routine["name"] == "bad":
            raise DaemonRequestError("ROUTINE_COORDINATOR_IDENTITY_MISMATCH", "moved")
        return {"actor": routine["produces"], "changed": False}

    app._ensure_routine_coordinator_from_specs = ensure
    app._log = lambda _level, _component, event, **fields: logs.append((event, fields))

    app._reconcile_routine_coordinators()

    assert calls == ["bad", "good"]
    assert [event for event, _fields in logs] == [
        "routine.coordinator.reconcile_failed",
        "routine.coordinator.reconciled",
    ]
    assert reported == [
        {"name": "bad", "code": "ROUTINE_COORDINATOR_IDENTITY_MISMATCH", "detail": "moved"}
    ]


def test_startup_reads_desired_state_once_for_all_coordinators() -> None:
    app = object.__new__(DaemonApplication)
    app.owner = "owner"
    app.node_id = "new-node"
    routines = [
        {"name": name, "produces": f"agent:owner:new-node:{name}"}
        for name in ("first", "second")
    ]
    app._routine_service = SimpleNamespace(list=lambda: {"routines": routines})
    reads = []

    def load():
        reads.append(True)
        return SimpleNamespace(adapters=(), harnesses=tuple(
            SimpleNamespace(
                name=row["name"], harness="pi",
                nickname=f"routine:{row['name']}:coordinator",
            )
            for row in routines
        ))

    app.desired_state = SimpleNamespace(load=load)
    logs = []
    app._log = lambda _level, _component, event, **fields: logs.append((event, fields))

    app._reconcile_routine_coordinators()

    assert len(reads) == 1
    assert [event for event, _ in logs] == ["routine.coordinator.reconciled"] * 2
    assert all(fields["changed"] is False for _, fields in logs)


def test_corrupt_projection_is_explicit_instead_of_aborting_the_read() -> None:
    facade = object.__new__(RoutineFacade)
    facade._load_authored = load_authored_routine
    projection = facade._projection_of(
        RoutineSnapshot(
            routine=RoutineRow(
                name="selfdrive",
                yaml_text="version: 1\nname: selfdrive\nproduces: not-an-agent\n",
                owner="agent:test:isolated:coordinator",
                enabled=True,
                next_due_ms=1,
                source_error_streak=0,
                outcomes="[]",
                created_at_ms=1,
            ),
            in_flight=(),
        )
    ).to_payload()

    assert projection["readable"] is False
    assert "canonical agent URI" in str(projection["schemaError"])
    assert projection["produces"] == "not-an-agent"


class _Pac:
    """The two calls a reserve, a pause and a resume need from PAC."""

    def rearm_boundary(self, *, routine_name: str) -> int:
        return 0

    def status(self, *, graph_id: str) -> dict[str, object]:
        return {"state": "running"}


def _reserved_service(tmp_path) -> RoutineService:
    return RoutineService(
        pac=_Pac(), alarm=object(), state_dir=tmp_path, load_authored=load_authored_routine,
        actor_host_fallback=standalone_actor_host_registry,
    )


_SELFDRIVE = dict(
    owner="agent:test:isolated:coordinator", escalate_to="user:test",
    tier_launches=TIER_LAUNCHES,
)


def test_reserve_refuses_a_registration_the_caller_did_not_confirm(tmp_path) -> None:
    """A removal is reserved for the registration the caller confirmed, or not at all."""
    service = _reserved_service(tmp_path)
    text = render_template("selfdrive", **_SELFDRIVE)
    try:
        service.add(yaml_text=text, owner="user:test")
        confirmed = service.status(name="selfdrive")["registrationId"]
        service.remove(name="selfdrive")
        service.add(yaml_text=text, owner="user:test")
        replacement = service.status(name="selfdrive")["registrationId"]
        assert replacement != confirmed

        with pytest.raises(RoutineServiceError) as refused:
            service.reserve_remove(
                name="selfdrive", reservation_id="remove-1",
                expected_registration_id=confirmed,
            )
        assert refused.value.code == "ROUTINE_COORDINATOR_CONFLICT"
        assert service._projection.removal_reservation("selfdrive") is None
        with pytest.raises(RoutineServiceError) as not_reserved:
            service.remove(name="selfdrive", reservation_id="remove-1")
        assert not_reserved.value.code == "ROUTINE_COORDINATOR_CONFLICT"

        reserved = service.reserve_remove(
            name="selfdrive", reservation_id="remove-2",
            expected_registration_id=replacement,
        )
        assert reserved["registrationId"] == replacement
        reservation = service._projection.removal_reservation("selfdrive")
        assert reservation is not None and reservation.registration_id == replacement
    finally:
        service.close()


def test_reserved_row_cannot_be_replaced_before_the_delete(tmp_path) -> None:
    """Between reserve and delete no path puts another task of the same name in the row."""
    service = _reserved_service(tmp_path)
    text = render_template("selfdrive", **_SELFDRIVE)
    try:
        service.add(yaml_text=text, owner="user:test", enabled=True)
        confirmed = service.status(name="selfdrive")["registrationId"]
        service.reserve_remove(
            name="selfdrive", reservation_id="remove-1", expected_registration_id=confirmed,
        )

        def still_confirmed() -> bool:
            reservation = service._projection.removal_reservation("selfdrive")
            return (
                service.status(name="selfdrive")["registrationId"] == confirmed
                and reservation is not None
                and reservation.reservation_id == "remove-1"
                and reservation.registration_id == confirmed
            )

        answers: dict[str, str] = {}
        for label, attempt in (
            ("add", lambda: service.add(yaml_text=text, owner="user:test", enabled=True)),
            ("set", lambda: service.set(name="selfdrive", yaml_text=text)),
            ("resume", lambda: service.resume(name="selfdrive")),
            ("pause", lambda: service.pause(name="selfdrive")),
            ("remove", lambda: service.remove(name="selfdrive")),
        ):
            try:
                attempt()
            except RoutineServiceError as refused:
                answers[label] = refused.code
            else:
                answers[label] = "accepted"
            assert still_confirmed(), f"{label} ({answers[label]}) replaced the reserved row"

        assert answers["add"] == "ROUTINE_EXISTS"
        assert answers["set"] == "ROUTINE_BUSY"
        assert answers["remove"] == "ROUTINE_BUSY"
        assert service.remove(name="selfdrive", reservation_id="remove-1")["removed"] is True
        assert service.list() == {"routines": []}
    finally:
        service.close()


def test_invalid_stored_routine_is_visible_removable_and_does_not_hide_siblings(
    tmp_path,
) -> None:
    service = RoutineService(pac=object(), alarm=object(), state_dir=tmp_path, load_authored=load_authored_routine, actor_host_fallback=standalone_actor_host_registry)
    text = render_template(
        "selfdrive",
        owner="agent:test:isolated:coordinator",
        escalate_to="user:test",
        tier_launches=TIER_LAUNCHES,
    )
    healthy = text.replace("name: selfdrive", "name: healthy").replace(
        "agent:test:isolated:coordinator",
        "agent:test:isolated:healthy",
    )
    unexpected: str | None = None
    routines: list[dict[str, object]] = []
    corrupt: dict[str, object] = {}
    healthy_status: dict[str, object] = {}
    removed: dict[str, object] = {}
    remaining: list[dict[str, object]] = []
    try:
        service.add(yaml_text=text, owner="agent:test:isolated:coordinator")
        service.add(yaml_text=healthy, owner="agent:test:isolated:healthy")
        with sqlite3.connect(tmp_path / "routines.sqlite3") as db:
            db.execute(
                "UPDATE routines SET yaml_text=? WHERE name='selfdrive'",
                ("version: 1\nname: selfdrive\nproduces: not-an-agent\n",),
            )
            db.commit()

        routines = service.list()["routines"]
        corrupt = service.status(name="selfdrive")
        healthy_status = service.status(name="healthy")
        removed = service.remove(name="selfdrive")
        remaining = service.list()["routines"]
    except Exception as error:  # mutation must still reach teardown cleanly
        unexpected = f"{type(error).__name__}: {error}"
    finally:
        service.close()

    assert unexpected is None
    assert [item["name"] for item in routines] == ["selfdrive", "healthy"]
    assert corrupt["readable"] is False
    assert "canonical agent URI" in str(corrupt["schemaError"])
    assert corrupt["produces"] == "not-an-agent"
    assert "schemaError" not in healthy_status
    assert removed["removed"] is True
    assert [item["name"] for item in remaining] == ["healthy"]


def test_unreadable_routine_retires_only_marker_owned_coordinator() -> None:
    app = object.__new__(DaemonApplication)
    app.owner = "test"
    app.node_id = "isolated"
    app.desired_state = SimpleNamespace(
        load=lambda: SimpleNamespace(
            harnesses=(
                SimpleNamespace(
                    name="coordinator",
                    nickname="routine:selfdrive:coordinator",
                    harness="codex",
                ),
            )
        )
    )
    calls: list[tuple[str, dict[str, str]]] = []
    app.handle = lambda method, params: calls.append((method, params)) or {
        "removed": True
    }

    result = app._retire_routine_coordinator(
        {
            "name": "selfdrive",
            "produces": "not-an-agent",
            "schemaError": "produces must be canonical",
        }
    )

    assert calls == [("down", {"target": "coordinator", "provider": "codex"})]
    assert result == {
        "actor": "agent:test:isolated:coordinator",
        "retired": True,
        "changed": True,
    }


def test_routine_coordinator_uses_shared_matrix_resolver(monkeypatch) -> None:
    from mobe.core.app.application.model_binding.admission import ROUTINE_NEEDS_MODEL

    app = object.__new__(DaemonApplication)
    app.owner = "test"
    app.node_id = "isolated"
    app.desired_state = SimpleNamespace(
        load=lambda: SimpleNamespace(harnesses=(), adapters=())
    )
    calls: list[str] = []
    starts: list[dict[str, object]] = []

    def resolve(tier):
        calls.append(tier)
        return SimpleNamespace(harness="codex", provider=None, model="group/work")

    monkeypatch.setattr("mobe.core.domain.messaging.dispatch.matrix.resolve", resolve)

    def start(method, params):
        starts.append(params)
        return {
            "actor": "agent:test:isolated:coordinator",
            "operation": params["operationId"],
        }

    app.handle = start
    app._ipc_lifecycle_start = start
    with pytest.raises(DaemonRequestError) as refused:
        app._ensure_routine_coordinator(
            {
                "name": "selfdrive",
                "produces": "agent:test:isolated:coordinator",
            },
            recovering=False,
        )
    assert refused.value.code == ipc_errors.MODEL_CONFIGURATION_INCOMPLETE
    assert refused.value.data == {"phase": "bind", "reason": "model-not-chosen"}
    assert ROUTINE_NEEDS_MODEL in str(refused.value)
    assert calls == [] and starts == []

    result = app._ensure_routine_coordinator(
        {
            "name": "selfdrive",
            "produces": "agent:test:isolated:coordinator",
            "launch": {"harness": "codex", "model": "group/work"},
        },
        recovering=False,
    )
    assert calls == []
    assert len(starts) == 1
    assert starts[0]["provider"] == "codex"
    assert starts[0]["model"] == "group/work"
    assert starts[0]["headless"] is False
    assert result["actor"] == "agent:test:isolated:coordinator"


def test_missing_coordinator_is_not_reported_retired() -> None:
    app = object.__new__(DaemonApplication)
    app.owner = "test"
    app.node_id = "isolated"
    app.desired_state = SimpleNamespace(
        load=lambda: SimpleNamespace(harnesses=())
    )
    result = app._retire_routine_coordinator(
        {
            "name": "selfdrive",
            "produces": "agent:test:isolated:coordinator",
        }
    )
    assert result == {
        "actor": "agent:test:isolated:coordinator",
        "retired": False,
        "changed": False,
    }


def test_startup_reconciles_routine_coordinators_only_after_restore_opens(
    tmp_path, monkeypatch
) -> None:
    """Restore selects its rows first; the coordinator reconcile runs when the gate opens."""

    from tests.support.runtime.cell_delivery.composition_probe import _probe

    app, _captured, _links = _probe(monkeypatch, tmp_path)
    service = SimpleNamespace(
        recover=lambda: 0,
        list=lambda: {"routines": []},
        close=lambda: None,
        migrated_u3={"effects": (), "inFlight": ()},
    )
    app._routine_runtime_factory = lambda deps: SimpleNamespace(
        service=service, coordinator=None, routine_exists=lambda name: False
    )
    reconciled: list[bool] = []
    app._reconcile_routine_coordinators = lambda: reconciled.append(
        app._cell_reconcile_barrier.is_open
    )
    try:
        app._start_runtime()
        assert app._routine_service is service
        assert reconciled == []
        app._cell_reconcile_barrier.open()
        assert reconciled == [True]
    finally:
        app._close()
        app.agents.close()


def test_routine_coordinator_launch_waits_for_registration_not_for_the_agents() -> None:
    app = object.__new__(DaemonApplication)
    app.owner = "test"
    app.node_id = "isolated"
    app.desired_state = SimpleNamespace(
        load=lambda: SimpleNamespace(harnesses=(), adapters=())
    )
    app._restore_done = threading.Event()
    app._cell_reconcile_barrier = CellReconcileStartBarrier()
    app._cell_reconcile_barrier.close()
    launches: list[dict[str, object]] = []

    def launch(method, params):
        launches.append(params)
        return {"actor": "agent:test:isolated:coordinator"}

    app._ipc_lifecycle_start = launch
    routine = {
        "name": "selfdrive",
        "produces": "agent:test:isolated:coordinator",
        "launch": {"harness": "codex", "model": "gpt-5.6-luna"},
    }
    with pytest.raises(ipc_errors.DaemonRestoringError):
        app._ensure_routine_coordinator(routine, recovering=False)
    assert launches == []

    app._restore_done.set()
    assert not app._cell_reconcile_barrier.is_open
    result = app._ensure_routine_coordinator(routine, recovering=False)
    assert len(launches) == 1
    assert result["actor"] == "agent:test:isolated:coordinator"



_DUTY_YAML = (
    "version: 2\nmode: scheduled\nname: duty\nschedule:\n  interval: 15m\n"
    "actor: agent:o:n:duty\ntask: Check progress.\n"
    "on_task_timeout:\n  action: escalate\n  escalate_to: user:test\n"
)


class _StartPac:
    def __init__(self) -> None:
        self.statuses: dict[str, dict[str, object]] = {}
        self.starts: list[str] = []

    def start_idempotent(self, **kwargs) -> dict[str, object]:
        graph_id = f"routine-duty-{len(self.starts):08d}"
        self.starts.append(graph_id)
        self.statuses[graph_id] = {"state": "running", "target": kwargs["target"]}
        return {"graphId": graph_id, "state": "running"}

    def status(self, *, graph_id: str) -> dict[str, object]:
        return self.statuses[graph_id]

    def rearm_boundary(self, *, routine_name: str) -> int:
        return 0


def _wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _claim_probe(tmp_path, monkeypatch) -> tuple[RoutineService, _StartPac, list[bool]]:
    database = tmp_path / "routines.sqlite3"
    seed = RoutineStore(database)
    seed.apply(routine=RoutineRow("duty", _DUTY_YAML, "user:test", True, 999_999, 0, "[]", 0, 1))
    seed.close()
    claims: list[bool] = []
    original_claim = _RegistryCore._claim_start

    def claim(self, command):
        admitted: list[bool] = []
        publish = self._publish

        def traced(output):
            if type(output).__name__ == "RoutineStartAdmission":
                admitted.append(output.admitted)
            publish(output)

        self._publish = traced
        try:
            original_claim(self, command)
        finally:
            self._publish = publish
        claims.extend(admitted)

    monkeypatch.setattr(_RegistryCore, "_claim_start", claim)
    pac = _StartPac()
    service = RoutineService(
        pac=pac, alarm=object(), state_dir=tmp_path, source_query=lambda _filter: [],
        load_authored=load_authored_routine,
        actor_host_fallback=standalone_actor_host_registry,
    )
    return service, pac, claims


def _inject_start(service: RoutineService, tmp_path) -> None:
    generation = service._handle.snapshot().generation
    row = service._projection.get_routine("duty")
    effect = RoutinePacEffect(
        effect_id="routine-io-claim-probe", parent_correlation_id="cycle-claim-probe",
        generation=generation, version=row.version, routine_name="duty", task_uuid="claim-probe",
        operation="pac.start", target="agent:o:n:duty", task_text="do it",
        escalate_to="user:test", timeout_seconds=60.0, sender="user:test",
    )
    writer = RoutineStore(tmp_path / "routines.sqlite3")
    try:
        writer.apply(
            cycle=RoutineCycleRow(
                "cycle-claim-probe", "duty", generation, row.version, pending_start=1,
            ),
            add_effects=(RoutineRegistry.effect_row(effect),),
        )
    finally:
        writer.close()


def test_reserved_start_refused_and_graph_closed(tmp_path, monkeypatch) -> None:
    """A start claimed between reserve and pause is refused, so deletion leaves no open graph."""
    service, pac, claims = _claim_probe(tmp_path, monkeypatch)
    at_reserve = threading.Event()
    release = threading.Event()
    original_reserve = service.reserve_remove

    def reserve(**kwargs):
        result = original_reserve(**kwargs)
        at_reserve.set()
        assert release.wait(10.0)
        return result

    monkeypatch.setattr(service, "reserve_remove", reserve)
    closes: list[tuple[str, str]] = []
    coordinator = RoutineCoordinator(
        state_dir=tmp_path, routines=service,
        ensure_coordinator=lambda routine: {"actor": routine["actor"]},
        retire_coordinator=lambda routine: {"actor": routine["actor"]},
        close_graph=lambda graph_id, actor: closes.append((graph_id, actor)),
        load_authored=load_authored_routine,
        actor_host_fallback=standalone_actor_host_registry,
    )
    result = None
    try:
        assert coordinator.begin(
            remove_command(operation_id="remove-1", name="duty", enforce_last=False)
        ) is PortAdmission.ACCEPTED
        assert at_reserve.wait(3.0), "the saga did not reach reserve"
        assert service._projection.removal_reservation("duty") is not None
        _inject_start(service, tmp_path)
        assert _wait_for(lambda: bool(claims), 3.0), "the start was never claimed"
    finally:
        release.set()
        try:
            result = coordinator.wait("remove-1", 5.0)
        finally:
            coordinator.close(3.0)
            service.close()

    assert claims and not any(claims), claims
    assert pac.starts == []
    assert result["removed"] is True
    assert pac.statuses == {}
    assert closes == []


def test_cancelled_removal_leaves_the_task_able_to_start(tmp_path, monkeypatch) -> None:
    """Cancelling the reservation lifts the same refusal and the pending start is admitted."""
    service, pac, claims = _claim_probe(tmp_path, monkeypatch)
    try:
        service.reserve_remove(name="duty", reservation_id="remove-1")
        _inject_start(service, tmp_path)
        assert _wait_for(lambda: bool(claims), 3.0), "the start was never claimed"
        reserved_claims = list(claims)
        reserved_starts = list(pac.starts)
        service.cancel_remove(name="duty", reservation_id="remove-1")
        assert _wait_for(lambda: bool(pac.starts), 3.0), "the start did not resume after cancel"
        resumed_claims = list(claims)
    finally:
        service.close()

    assert reserved_claims and not any(reserved_claims), reserved_claims
    assert reserved_starts == []
    assert any(resumed_claims), resumed_claims
    assert len(pac.starts) == 1
