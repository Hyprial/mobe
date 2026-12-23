"""agent_entity: lifecycle scenarios.

Decision (S9 layer C/E, 2026-12-09): ``lifecycle.start``,
``lifecycle.resume.preflight``, ``agent.start.preflight`` and
``agent.resume.restore`` are deleted from the wire.  Launch scenarios drive the
internal funnel ``_ipc_lifecycle_start``; the foreign-owner refusal is pinned on
the funnel and on ``agent.start``; the restore and resume-preflight cases are
deleted with their methods.
"""

from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

from tests.support.agent_destroy import destroy_agent
import threading
import json
import sqlite3
from contextlib import closing
from pathlib import Path
import pytest
from mobe.core.app.application import DaemonRequestError
from mobe.core.domain.cells.kinds.agent.registry._base import RetiredHostingError
from mobe.kernel.impl.contracts.ports import PortAdmission
from mobe.core.app.daemon_wiring.routine_coordinator import RoutineCoordinatorAdapter

from mobe.kernel import HarnessLaunchSpec

from .legacy_hosted.test_squire_container_removed import OLD_TABLE
from .support import (
    NODE,
    URI,
    _close_test_applications as _close_test_applications,
    _scheduled_routine,
    add_bound_routine,
    address,
    legacy_home_template,
    application,
    enable_routine_coordinator,
    enable_routines,
    start_headless,
)
from tests.support.pac import TIER_LAUNCHES, load_authored_routine










def test_default_routine_renderer_preserves_name_substitution():
    from mobe.core.domain.pac.interface import load_routine_text
    from mobe.core.domain.pac.interface import render_template

    text = render_template(
        "agent-home-setup", owner=URI, escalate_to="user:op",
        name="resident-home-setup",
        tier_launches=TIER_LAUNCHES,
    )
    spec = load_routine_text(text, tier_launches=TIER_LAUNCHES)

    assert spec.name == "resident-home-setup"
    assert spec.actor == URI


@pytest.mark.parametrize("hosted_by", ["host-invite", None], ids=["retired-hosted", "foreign-local"])
@pytest.mark.parametrize("method", ["funnel", "agent.start"])
def test_foreign_owner_legacy_hosted_agent_cannot_start(
    tmp_path: Path, method: str, hosted_by: str | None
) -> None:
    database = tmp_path / "agents.sqlite3"
    legacy_uri = f"agent:visitor:{NODE}:legacy"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(OLD_TABLE)
        db.execute(
            "INSERT INTO agents(actor, owner, machine, uri, entity_token, created_at_ms, hosted_by) "
            "VALUES(?, ?, ?, ?, ?, 1, ?)",
            ("legacy", "visitor", NODE, legacy_uri, "a" * 32, hosted_by),
        )
    app = application(tmp_path)
    params = {"name": "legacy", "harness": "pi"}

    expected_error = (
        RetiredHostingError
        if method == "funnel" and hosted_by is not None
        else DaemonRequestError
    )
    with pytest.raises(expected_error) as failure:
        if method == "funnel":
            app._ipc_lifecycle_start(  # noqa: SLF001
                "lifecycle.start", {**params, "provider": "pi", "headless": True, "cwd": "/work"},
            )
        else:
            app.handle(method, {**params, "cwd": str(tmp_path)})

    assert failure.value.code == "INVALID_ARGUMENT"
    assert app.desired_state.load().harnesses == ()
    assert app._harnesses.running == {}
    if hosted_by is not None:
        with closing(sqlite3.connect(database)) as db:
            assert db.execute(
                "SELECT hosted_by, uri FROM agents WHERE actor = 'legacy'"
            ).fetchone() == (hosted_by, legacy_uri)


def test_default_routine_renderer_rejects_unknown_template_with_name_substitution():
    from mobe.core.domain.pac.interface import render_template

    with pytest.raises(ValueError, match="unknown routine template: protocol-negative"):
        render_template(
            "protocol-negative", owner=URI, escalate_to="user:op",
            name="resident-home-setup",
            tier_launches=TIER_LAUNCHES,
        )


def _admit_legacy_default(app):
    """Replay an add with the compensation payload produced by the old daemon."""
    original = app.agents.create("foo")
    name, text = legacy_home_template(original)
    result = app._routine_coordinator.begin_add(
        operation_id=f"agent-default-routine:{original.entity_token}",
        name=name, yaml_text=text, owner=f"user:{original.owner}", produces=None,
        agent_compensation={
            "actor": original.actor,
            "expected_entity_token": original.entity_token,
            "settlement_id": f"agent-default-compensation:{original.entity_token}",
        },
    )
    assert result is PortAdmission.ACCEPTED
    return original


def test_accepted_legacy_add_can_complete_beside_a_new_unbound_agent(tmp_path: Path) -> None:
    app = application(tmp_path)
    enable_routines(app, tmp_path)
    enable_routine_coordinator(app, tmp_path)
    original = _admit_legacy_default(app)
    operation_id = f"agent-default-routine:{original.entity_token}"
    app._routine_coordinator.wait(operation_id, timeout=3)
    receipt = app._agent_registry.home_receipt(original.actor)
    assert app.handle("agent.create", {"name": "later"})["created"]
    rows = app.handle("routine.list", {"actor": "user:op"})["routines"]
    assert [(row["name"], row["actor"], row["enabled"]) for row in rows] == [
        (legacy_home_template(original)[0], original.uri, True),
    ]
    assert app._agent_registry.home_receipt(original.actor) == receipt


def _compensate_without_freezing(app, original) -> None:  # type: ignore[no-untyped-def]
    """Roll back ``original`` the way a saga compensation does.
    """

    settled = app.agents.settle_destroy(
        f"agent-default-compensation:{original.entity_token}:test",
        original.actor,
        expected_entity_token=original.entity_token,
    )
    assert settled.disposition == "destroyed"


@pytest.mark.parametrize("recreate", [False, True])
def test_default_routine_timeout_late_failure_cas_compensates_original(
    tmp_path: Path, recreate: bool,
) -> None:
    from mobe.core.domain.pac.routine.execution.coordinator import (
        RoutineCoordinator,
        RoutineCoordinatorError,
    )

    app = application(tmp_path)
    enable_routines(app, tmp_path)
    assert app._routine_service is not None
    entered = threading.Event()
    release = threading.Event()

    def fail_late(_routine):
        entered.set()
        assert release.wait(3.0)
        raise RoutineCoordinatorError(
            "SYNTHETIC_ROUTINE_FAILURE", "late failure", "unused"
        )

    coordinator = RoutineCoordinator(
        state_dir=tmp_path,
        routines=app._routine_service.service,
        ensure_coordinator=fail_late,
        retire_coordinator=lambda _routine: None,
        close_graph=lambda _graph, _actor: None,
        compensate_agent=app._compensate_default_agent_incarnation,
        load_authored=load_authored_routine,
    actor_host_fallback=standalone_actor_host_registry)
    app._routine_coordinator = RoutineCoordinatorAdapter(coordinator)
    settled_wait = coordinator.wait
    try:
        original = _admit_legacy_default(app)
        assert entered.wait(1.0)
        if recreate:
            _compensate_without_freezing(app, original)
            successor = app.agents.create("foo")
            assert successor.entity_token != original.entity_token
        release.set()
        with pytest.raises(RoutineCoordinatorError) as late:
            settled_wait(f"agent-default-routine:{original.entity_token}", 3.0)
        assert late.value.code == "SYNTHETIC_ROUTINE_FAILURE"
        current = app.agents.get("foo")
        assert (current is not None) is recreate
        if recreate:
            assert current is not None
            assert current.entity_token == successor.entity_token
    finally:
        release.set()


def test_default_routine_compensation_joins_accepted_destroy_after_home_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Production-shaped RED: destroy commits revoke before slow home cleanup.

    A fresh-correlation retry sees no Agent row and cannot join the original
    late completion.  The corrected path must retain one exact destroy
    correlation until the real Agent owner settles cleanup.
    """

    from mobe.core.runtime.agent.home.effects import CleanupHome
    from mobe.core.domain.pac.routine.execution.coordinator import (
        RoutineCoordinator,
        RoutineCoordinatorError,
    )

    app = application(tmp_path)
    enable_routines(app, tmp_path)
    assert app._routine_service is not None
    provisioner = app._agent_registry._home
    assert provisioner is not None
    setup_entered = threading.Event()
    release_setup = threading.Event()
    cleanup_entered = threading.Event()
    release_cleanup = threading.Event()
    original_cleanup = provisioner.cleanup

    def fail_late(_routine):
        setup_entered.set()
        assert release_setup.wait(10.0)
        raise RoutineCoordinatorError(
            "SYNTHETIC_ROUTINE_FAILURE", "late setup failure", "unused"
        )

    def slow_cleanup(receipt, *, expected_token):  # type: ignore[no-untyped-def]
        cleanup_entered.set()
        assert release_cleanup.wait(15.0)
        return original_cleanup(receipt, expected_token=expected_token)

    monkeypatch.setattr(provisioner, "cleanup", slow_cleanup)
    coordinator = RoutineCoordinator(
        state_dir=tmp_path,
        routines=app._routine_service.service,
        ensure_coordinator=fail_late,
        retire_coordinator=lambda _routine: None,
        close_graph=lambda _graph, _actor: None,
        compensate_agent=app._compensate_default_agent_incarnation,
        load_authored=load_authored_routine,
    actor_host_fallback=standalone_actor_host_registry)
    app._routine_coordinator = RoutineCoordinatorAdapter(coordinator)
    settled_wait = coordinator.wait
    try:
        original = _admit_legacy_default(app)
        assert setup_entered.wait(1.0)
        release_setup.set()
        assert cleanup_entered.wait(3.0)

        # Agent identity revocation is already committed before CleanupHome.
        assert app._agent_registry.get("foo") is None
        cleanup = app._agent_registry.prepare_cleanup_revoked_home("foo")
        assert cleanup is not None
        assert isinstance(cleanup.plan, CleanupHome)
        assert cleanup.plan.receipt.entity_token == original.entity_token
        assert cleanup.plan.receipt.status == "revoked"

        # Cross the real AgentDirectoryFacade wait budget, then let the exact
        # accepted home effect finish.  A fresh UUID retry cannot observe it.
        assert not release_cleanup.wait(5.2)
        release_cleanup.set()
        operation_id = f"agent-default-routine:{original.entity_token}"
        with pytest.raises(RoutineCoordinatorError) as settled:
            settled_wait(operation_id, 3.0)
        assert settled.value.code == "SYNTHETIC_ROUTINE_FAILURE"
    finally:
        release_setup.set()
        release_cleanup.set()


@pytest.mark.parametrize("reject_retirement", [False, True], ids=["no-refs", "rollback"])
def test_plan_atomic_even_without_refs(tmp_path: Path, reject_retirement: bool) -> None:
    from dataclasses import replace

    from mobe.core.app.composition import DomainCommandError
    from mobe.identity import DestroyPlan

    with closing(sqlite3.connect(tmp_path / "agents.sqlite3")) as db, db:
        db.execute(OLD_TABLE)
    app = application(tmp_path)
    agent = app.agents.create("foo")
    plan = DestroyPlan(agent.agent_id, agent.entity_token, agent.actor, ("reg-1",), "1", None)
    reservation = app._reserve_agent_destroy(agent.actor)
    try:
        if reject_retirement:
            app.agents.record_session_ref(agent.actor, agent.entity_token, "historical")
            with closing(sqlite3.connect(tmp_path / "agents.sqlite3")) as db, db:
                db.execute(
                    "CREATE TRIGGER reject_historical_ref BEFORE INSERT ON retired_session_refs "
                    "WHEN NEW.session_ref = 'historical' BEGIN "
                    "SELECT RAISE(ABORT, 'injected retirement write failure'); END"
                )
            with pytest.raises(DomainCommandError, match="injected retirement write failure"):
                app.agents.save_destroy_plan(plan, ("current",), reservation_token=reservation.reservation_token)
            assert app.agents.list_destroy_plans() == ()
            assert not app.agents.is_session_ref_retired(agent.actor, "current")
            with closing(sqlite3.connect(tmp_path / "agents.sqlite3")) as db, db:
                assert db.execute("SELECT COUNT(*) FROM agent_destroy_plans").fetchone() == (0,)
                assert db.execute("SELECT COUNT(*) FROM retired_session_refs").fetchone() == (0,)
                db.execute("DROP TRIGGER reject_historical_ref")
        app.agents.save_destroy_plan(
            plan, ("current",) if reject_retirement else (), reservation_token=reservation.reservation_token
        )
        assert app.agents.list_destroy_plans() == ((plan, agent),)
        if reject_retirement:
            assert app.agents.is_session_ref_retired(agent.actor, "historical")
            assert app.agents.is_session_ref_retired(agent.actor, "current")
    finally:
        app._release_agent_destroy_reservation(reservation.reservation_token)
    app._close()
    app._close_home_lease()

    restarted = application(tmp_path)
    assert restarted.agents.find_destroy_plan(agent.agent_id) == (plan, agent)
    restarted.agents.record_destroy_step(plan, step="2", last_error="interrupted")
    with pytest.raises(DomainCommandError, match="changed"):
        restarted.agents.remove_destroy_plan(plan)
    current = replace(plan, step="2", last_error="interrupted")
    assert restarted.agents.find_destroy_plan(agent.agent_id) == (current, agent)
    restarted.agents.remove_destroy_plan(current)
    assert restarted.agents.list_destroy_plans() == ()


@pytest.mark.parametrize("table", ["retired_session_refs", "agent_destroy_plans"])
def test_destroy_plan_publishes_without_post_commit_reads(tmp_path: Path, table: str) -> None:
    from mobe.identity import DestroyPlan

    app = application(tmp_path)
    agent = app.agents.create("foo")
    plan = DestroyPlan(agent.agent_id, agent.entity_token, agent.actor, (), "1", None)
    reservation = app._reserve_agent_destroy(agent.actor)
    db = app._agent_registry._db

    deny = False

    def trace(statement):
        nonlocal deny
        deny = not db.in_transaction and statement.startswith("SELECT ") and f"FROM {table}" in statement

    db.set_progress_handler(lambda: int(deny), 1)
    db.set_trace_callback(trace)
    try:
        app.agents.save_destroy_plan(plan, ("current",), reservation_token=reservation.reservation_token)
    finally:
        db.set_trace_callback(None)
        db.set_progress_handler(None, 0)
        app._release_agent_destroy_reservation(reservation.reservation_token)
    assert app.agents.is_session_ref_retired(agent.actor, "current")
    assert app.agents.find_destroy_plan(agent.agent_id) == (plan, agent)


def test_bad_destroy_plan_does_not_block_other_agents(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    from mobe.identity import DestroyPlan

    first = application(tmp_path)
    other = first.agents.create("other")
    first._close()
    first._close_home_lease()
    with closing(sqlite3.connect(tmp_path / "agents.sqlite3")) as db, db:
        db.execute(
            "INSERT INTO agent_destroy_plans VALUES (?, ?, ?, ?, ?, ?)",
            (other.agent_id, "f" * 32, "foo", "[]", "1", None),
        )

    app = application(tmp_path)
    assert app.agents.list_destroy_plans() == ()
    assert app.agents.require("other") == other
    agent = app.agents.create("foo")
    plan = DestroyPlan(agent.agent_id, agent.entity_token, agent.actor, (), "1", None)
    reservation = app._reserve_agent_destroy(agent.actor)
    try:
        app.agents.save_destroy_plan(plan, (), reservation_token=reservation.reservation_token)
    finally:
        app._release_agent_destroy_reservation(reservation.reservation_token)
    assert app.agents.find_destroy_plan("foo") == (plan, agent)
    assert sum("invalid destroy plan" in item.message for item in caplog.records) == 1


def _save_test_destroy_plan(app, agent):
    from mobe.identity import DestroyPlan

    plan = DestroyPlan(agent.agent_id, agent.entity_token, agent.actor, (), "1", None)
    reservation = app._reserve_agent_destroy(agent.actor)
    try:
        app.agents.save_destroy_plan(plan, (), reservation_token=reservation.reservation_token)
    finally:
        app._release_agent_destroy_reservation(reservation.reservation_token)
    return plan


def test_plan_holds_both_names_after_delete(tmp_path: Path) -> None:
    from mobe.core.app.composition import DomainCommandError

    app = application(tmp_path)
    app.agents.create("other")
    app.agents.create("foo")
    agent = app.agents.rename("foo", "alias")
    plan = _save_test_destroy_plan(app, agent)
    with pytest.raises(DaemonRequestError) as reuse:
        app.handle("agent.create", {"name": "foo", "existing": "reuse"})
    assert reuse.value.code == "AGENT_EXISTS"
    reservation = app._reserve_agent_destroy(agent.actor)
    try:
        with pytest.raises(DomainCommandError) as wrong_token:
            app.agents.settle_destroy("test:wrong-reservation", "foo", expected_entity_token=agent.entity_token, reservation_token="wrong")
        assert wrong_token.value.code == "AGENT_LAUNCH_IN_PROGRESS"
        assert app.agents.settle_destroy("test:plan", "foo", expected_entity_token=agent.entity_token, reservation_token=reservation.reservation_token).disposition == "destroyed"
        with pytest.raises(DomainCommandError) as duplicate:
            app._reserve_agent_destroy(agent.actor)
        assert duplicate.value.code == "AGENT_LAUNCH_IN_PROGRESS"
    finally:
        app._release_agent_destroy_reservation(reservation.reservation_token)
    assert app.agents.get("foo") is None
    from mobe.core.domain.cells.kinds.agent.actor.ports import CreateAgentCommand
    from mobe.core.domain.cells.kinds.agent.registry._base import AgentExistsError
    from mobe.kernel import LifecycleMutationRequest

    def stored_record():
        with closing(sqlite3.connect(tmp_path / "agents.sqlite3")) as db:
            return db.execute("SELECT * FROM lifecycle_resources WHERE resource_key='agent-record:foo'").fetchone()

    before = stored_record()
    for name, token in (("foo", "old-resource-token"), ("foo", None), ("alias", None)):
        request = LifecycleMutationRequest("create", "attempt", "operation", token, CreateAgentCommand("create", name))
        with pytest.raises(AgentExistsError):
            app._agent_registry._begin_home_lifecycle(request)
        assert stored_record() == before
    for key in ("foo", "alias", agent.agent_id, agent.uri, f"agent:{agent.owner}:{agent.machine}:alias"):
        assert app.agents.find_destroy_plan(key) == (plan, agent)
    assert app.agents.find_destroy_plan(f"agent:{agent.owner}:another-node:foo") is None
    assert app.agents.find_destroy_plan(f"agent:somebody-else:{agent.machine}:{agent.agent_id}") is None
    resumed = app._reserve_agent_destroy(agent.actor)
    try:
        with pytest.raises(DomainCommandError) as duplicate:
            app._reserve_agent_destroy(agent.actor)
        assert duplicate.value.code == "AGENT_LAUNCH_IN_PROGRESS"
        for name in ("foo", "alias"):
            with pytest.raises(DomainCommandError) as taken:
                app.agents.create(name)
            assert taken.value.code == "AGENT_EXISTS"
            with pytest.raises(DomainCommandError) as rename:
                app.agents.rename("other", name)
            assert rename.value.code == "AGENT_EXISTS"
    finally:
        app._release_agent_destroy_reservation(resumed.reservation_token)
    app.agents.remove_destroy_plan(plan)
    assert app.agents.create("foo").agent_id != agent.agent_id
    assert app.agents.create("alias").actor == "alias"


@pytest.mark.parametrize("operation", ["launch", "bind", "claim"])
def test_paused_plan_blocks_launch_and_main_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str,
) -> None:
    from mobe.core.app.composition import DomainCommandError

    first = application(tmp_path)
    agent = first.agents.create("mobe", preferred_harness="pi")
    _save_test_destroy_plan(first, agent)
    first._close()
    first._close_home_lease()
    app = application(tmp_path)
    if operation == "launch":
        with pytest.raises(DaemonRequestError):
            start_headless(app, "pi", agent.actor)
        assert not app.desired_state.load().harnesses
    elif operation == "bind":
        with pytest.raises(DomainCommandError) as bind:
            app._agent_liveness.bind(agent.uri, harness="pi", runtime="interactive", session_id="second")
        assert bind.value.code == "AGENT_LAUNCH_IN_PROGRESS"
        with pytest.raises(DomainCommandError) as login:
            app.agents.record_session_ref(agent.uri, agent.entity_token, "second")
        assert login.value.code == "AGENT_LAUNCH_IN_PROGRESS"
        assert app.agents.session_ref_history(agent.uri, agent.entity_token) == ()
    else:
        monkeypatch.setattr(app, "_bound_inbox_uid", lambda: "op")
        monkeypatch.setattr(app, "_read_main_agent_claim", lambda: {
            "actor": agent.actor, "entityToken": agent.entity_token, "atMs": agent.created_at_ms,
        })
        assert app._ensure_main_agent().actor == "mobe-2"
        assert not app.agents.require(agent.actor).is_main


def test_reopened_actor_skips_saved_binding_for_destroy_plan(tmp_path: Path) -> None:
    from mobe.kernel import HarnessLaunchSpec

    first = application(tmp_path)
    planned = first.agents.create("planned")
    healthy = first.agents.create("healthy")
    _save_test_destroy_plan(first, planned)
    for agent in (planned, healthy):
        first.desired_state.upsert_harness(HarnessLaunchSpec("pi", agent.actor, True, session_ref=agent.actor))
    first._close()
    first._close_home_lease()

    app = application(tmp_path)
    assert app._agent_liveness.binding(healthy.uri) is not None
    assert app._agent_liveness.binding(planned.uri) is None


@pytest.mark.parametrize("caller", ["routine", "landing", "rollback"])
@pytest.mark.parametrize("planned", [False, True])
def test_legacy_settlement_cannot_take_over_destroy_plan(tmp_path: Path, caller: str, planned: bool) -> None:
    from mobe.core.app.composition import DomainCommandError

    app = application(tmp_path)
    agent = app.agents.create("foo")
    plan = _save_test_destroy_plan(app, agent) if planned else None
    receipt = app._agent_registry.home_receipt(agent.actor)

    def settle():
        if caller == "routine":
            return app._compensate_default_agent_incarnation("test:compensate", agent.actor, agent.entity_token)
        if caller == "landing":
            return app.agents.settle_landing_destroy(agent.actor, expected_entity_token=agent.entity_token, operation_id="test:landing")
        return app.agents.destroy_landing_home(agent.actor, expected_entity_token=agent.entity_token)

    if planned:
        with pytest.raises(DomainCommandError) as rejected:
            settle()
        assert rejected.value.code == "AGENT_LAUNCH_IN_PROGRESS"
        assert app.agents.get(agent.actor) == agent
        assert app._agent_registry.home_receipt(agent.actor) == receipt
        assert app.agents.find_destroy_plan(agent.actor) == (plan, agent)
    else:
        assert settle() == ("destroyed" if caller == "landing" else True)
        assert app.agents.get(agent.actor) is None
        assert not Path(receipt.path).exists()


@pytest.mark.parametrize("fault", ["mismatch", "read", "write", "unknown-claim"])
def test_plan_home_settlement_skips_only_verified_leftovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str,
) -> None:
    from mobe.core.app.composition import DomainCommandError

    app = application(tmp_path)
    agent = app.agents.create("foo")
    plan = _save_test_destroy_plan(app, agent)
    receipt = app._agent_registry.home_receipt(agent.actor)
    root = Path(receipt.path)
    mirror = root / "state" / "home-receipt.json"
    if fault == "mismatch":
        payload = json.loads(mirror.read_text())
        payload["entityToken"] = "f" * 32
        mirror.write_text(json.dumps(payload))
    elif fault == "read":
        original_read = Path.read_text

        def unreadable(path, *args, **kwargs):
            if path == mirror:
                raise PermissionError("injected mirror read failure")
            return original_read(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", unreadable)
    elif fault == "unknown-claim":
        with closing(sqlite3.connect(tmp_path / "agents.sqlite3")) as db, db:
            db.execute(
                "INSERT INTO lifecycle_resources VALUES (?, ?, 1, '[]')",
                (f"agent-home-effect:create:{agent.actor}", "unreadable-claim"),
            )
    else:
        with closing(sqlite3.connect(tmp_path / "agents.sqlite3")) as db, db:
            db.execute(
                "CREATE TRIGGER fail_cleaned_receipt BEFORE UPDATE ON lifecycle_resources "
                "WHEN json_extract(NEW.payload, '$.status') = 'cleaned' BEGIN "
                "SELECT RAISE(ABORT, 'injected cleanup write failure'); END"
            )
    reservation = app._reserve_agent_destroy(agent.actor)
    try:
        if fault == "mismatch":
            settled = app.agents.settle_destroy("test:receipt", agent.actor, expected_entity_token=agent.entity_token, reservation_token=reservation.reservation_token)
            assert settled.disposition == "leftover"
            assert mirror.exists()
        else:
            with pytest.raises(DomainCommandError) as failure:
                app.agents.settle_destroy("test:receipt", agent.actor, expected_entity_token=agent.entity_token, reservation_token=reservation.reservation_token)
            assert failure.value.code != "AGENT_LAUNCH_IN_PROGRESS"
            if fault == "unknown-claim":
                assert "invalid-registry-receipt" in str(failure.value)
                assert mirror.exists()
    finally:
        app._release_agent_destroy_reservation(reservation.reservation_token)
    assert app._agent_registry.get(agent.actor) is None
    assert app.agents.get(agent.actor) is None
    assert app.agents.find_destroy_plan(agent.actor)[0] == plan


def test_exact_agent_destroy_settlement_recovers_revoked_home_after_restart(
    tmp_path: Path,
) -> None:
    from mobe.core.app.composition import DomainCommandError

    first = application(tmp_path)
    original = first.agents.create("foo")
    changed, reservation = first._agent_registry.prepare_destroy_record("foo")
    assert changed is True and reservation is not None
    assert first._agent_registry.get("foo") is None
    assert first._agent_registry.prepare_cleanup_revoked_home("foo") is not None
    first._close()
    first._close_home_lease()

    restarted = application(tmp_path)
    settled = restarted.agents.settle_destroy(
        "agent-default-compensation:restart",
        "foo",
        expected_entity_token=original.entity_token,
    )
    assert settled.disposition == "destroyed"
    assert restarted._agent_registry.get("foo") is None
    assert restarted._agent_registry.prepare_cleanup_revoked_home("foo") is None

    replay = restarted.agents.settle_destroy(
        "agent-default-compensation:restart",
        "foo",
        expected_entity_token=original.entity_token,
    )
    assert replay.disposition == "already-cleaned"

    with pytest.raises(DomainCommandError) as unknown:
        restarted.agents.settle_destroy(
            "agent-default-compensation:unknown",
            "never-existed",
            expected_entity_token="missing-entity",
        )
    assert unknown.value.code == "AGENT_DESTROY_SETTLEMENT_UNKNOWN"
    assert (
        restarted._agent_session_domains._agent_events._settlement_reservations
        == set()
    )


def test_exact_agent_destroy_settlement_preserves_same_name_successor(
    tmp_path: Path,
) -> None:
    app = application(tmp_path)
    original = app.agents.create("foo")
    _compensate_without_freezing(app, original)
    successor = app.agents.create("foo")
    assert successor.entity_token != original.entity_token

    settled = app.agents.settle_destroy(
        "agent-default-compensation:stale",
        "foo",
        expected_entity_token=original.entity_token,
    )
    assert settled.disposition == "stale-incarnation"
    assert app.agents.require("foo").entity_token == successor.entity_token


@pytest.mark.parametrize(
    "admission",
    [PortAdmission.OVERLOADED, PortAdmission.CLOSING],
)
def test_exact_agent_destroy_settlement_retires_pin_on_refused_admission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    admission: PortAdmission,
) -> None:
    from mobe.core.app.composition import DomainCommandError

    app = application(tmp_path)
    agent = app.agents.create("foo")
    events = app._agent_session_domains._agent_events
    monkeypatch.setattr(
        app._agent_session_domains.agent,
        "submit",
        lambda _command: admission,
    )

    with pytest.raises(DomainCommandError) as refused:
        app.agents.settle_destroy(
            f"agent-default-compensation:{admission.value}",
            "foo",
            expected_entity_token=agent.entity_token,
        )
    assert refused.value.code == f"PORT_{admission.value.upper()}"
    assert events._settlement_reservations == set()


def test_concurrent_removals_allow_zero_bindings(tmp_path: Path) -> None:
    from mobe.core.domain.pac.routine.execution.service import RoutineServiceError

    app = application(tmp_path)
    enable_routines(app, tmp_path)
    app.handle("agent.create", {"name": "foo"})
    add_bound_routine(app, "first", "foo")
    app.handle(
        "routine.add",
        {
            "yaml": _scheduled_routine("replacement", address(app, "foo")),
            "actor": "user:op",
        },
    )
    assert app._routine_service is not None
    names = [
        item["name"]
        for item in app.handle("routine.list", {"actor": "user:op"})["routines"]
    ]
    outcomes: list[str] = []

    def remove(name: str) -> None:
        try:
            app._routine_service.service.remove(name=name, enforce_last=True)
            outcomes.append("removed")
        except RoutineServiceError as error:
            outcomes.append(error.code)

    threads = [threading.Thread(target=remove, args=(name,)) for name in names]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(2.0)
        assert not thread.is_alive()
    assert sorted(outcomes) == ["removed", "removed"]
    assert app._routine_service.list()["routines"] == []


def test_agent_destroy_settles_bound_routine_before_entity_delete(
    tmp_path: Path,
) -> None:
    app = application(tmp_path)
    enable_routines(app, tmp_path)
    enable_routine_coordinator(app, tmp_path)
    app.handle("agent.create", {"name": "foo"})
    add_bound_routine(app, "first", "foo")
    result = destroy_agent(app, "foo")
    assert result["destroyed"] is True
    assert len(result["removedRoutines"]) == 1
    assert app.agents.get("foo") is None
    assert app._routine_service is not None
    assert app._routine_service.list()["routines"] == []


def test_agent_destroy_skips_registration_replaced_before_its_reservation(tmp_path, monkeypatch):
    app = application(tmp_path)
    enable_routine_coordinator(app, tmp_path)
    app.handle("agent.create", {"name": "foo"})
    agent = app.agents.require("foo")
    add_bound_routine(app, "first", "foo")
    original, = app.routines_bound_to_agent(agent)
    service = app._routine_service.service
    coordinator = app._routine_coordinator
    begin_remove = coordinator.begin_remove
    replacement_ids = []

    def replace_before_reserve(**kwargs):
        assert kwargs["expected_registration_id"] == original["registrationId"]
        assert service.remove(name="first", enforce_last=False)["removed"]
        add_bound_routine(app, "first", "foo")
        replacement, = app.routines_bound_to_agent(agent)
        replacement_ids.append(replacement["registrationId"])
        return begin_remove(**kwargs)

    monkeypatch.setattr(coordinator, "begin_remove", replace_before_reserve)
    preview = app.handle("agent.destroy.preview", {"name": "foo"})
    result = app.handle("agent.destroy", {"operationId": preview["operationId"]})
    assert result["destroyed"] is True and result["removedRoutines"] == []
    assert len(replacement_ids) == 1 and replacement_ids[0] != original["registrationId"]
    assert service.status(name="first")["registrationId"] == replacement_ids[0]


def test_agent_destroy_without_bound_routine_reports_empty_removals(
    tmp_path: Path,
) -> None:
    app = application(tmp_path)
    app.handle("agent.create", {"name": "foo"})
    result = destroy_agent(app, "foo")
    assert result["destroyed"] is True
    assert result["removedRoutines"] == []


# --------------------------------------------------------------------------
# Stored harnessArgs reach every launch path (pi P2 launch-trust defect A)
# --------------------------------------------------------------------------
#
# 2026-10-16 production: a resident pi agent whose record already carried
# ``harnessArgs: {"pi": ["--approve"]}`` still failed ``mobe start`` with
# "requires explicit --approve trust", because lifecycle.start built its
# HarnessLaunchSpec from the request params alone and never consulted the
# agent record.  The same gap would have hit daemon restore and routine wake.


def _stored_harness_args(app, name: str, args: list[str]) -> None:  # type: ignore[no-untyped-def]
    from mobe.identity import normalize_harness_args

    app.agents.create(
        name,
        harness_args=normalize_harness_args({"pi": args}),
        preferred_harness="pi",
    )


def _desired_args(app, name: str) -> tuple[str, ...]:  # type: ignore[no-untyped-def]
    return next(
        spec.args for spec in app.desired_state.load().harnesses if spec.name == name
    )


def test_explicit_start_merges_the_agents_stored_harness_args(
    tmp_path: Path,
) -> None:
    app = application(tmp_path)
    _stored_harness_args(app, "foo", ["--approve"])

    started = start_headless(app, "pi", "foo")

    assert started["ok"] is True
    assert _desired_args(app, "foo") == ("--approve",)


def test_explicit_start_args_win_and_stored_args_are_deduplicated(
    tmp_path: Path,
) -> None:
    app = application(tmp_path)
    _stored_harness_args(app, "foo", ["--approve", "--model", "stored"])

    app._ipc_lifecycle_start(  # noqa: SLF001
        "lifecycle.start",
        {
            "provider": "pi",
            "name": "foo",
            "headless": True,
            "cwd": "/work",
            "args": ["--model", "explicit"],
        },
    )

    assert _desired_args(app, "foo") == ("--model", "explicit", "--approve")


def test_routine_wake_up_merges_the_agents_stored_harness_args(
    tmp_path: Path,
) -> None:
    app = application(tmp_path)
    _stored_harness_args(app, "foo", ["--approve"])

    launched = app._ensure_routine_coordinator(
        {
            "name": "resident-routine",
            "produces": URI,
            "registrationId": "reg-1",
            "launch": {"harness": "pi"},
        },
        recovering=False,
    )

    assert launched is not None
    assert launched["actor"] == address(app, "foo")
    assert _desired_args(app, "foo") == ("--approve",)


def test_restore_merges_the_agents_stored_harness_args(tmp_path: Path) -> None:
    app = application(tmp_path)
    _stored_harness_args(app, "foo", ["--approve"])

    declared = app._classify_restore_specs(
        (HarnessLaunchSpec("pi", "foo", True, cwd="/work"),)
    )

    assert tuple(spec.args for spec in declared) == (("--approve",),)


def test_explicit_codex_short_option_still_wins(tmp_path: Path) -> None:
    """A stored Codex ``-a on-request`` must not survive ``-a never``."""

    app = application(tmp_path)
    app.agents.create(
        "foo",
        harness_args={"codex": ("-a", "on-request")},
        preferred_harness="codex",
    )

    app._ipc_lifecycle_start(  # noqa: SLF001
        "lifecycle.start",
        {
            "provider": "codex",
            "name": "foo",
            "headless": True,
            "cwd": "/work",
            "args": ["-a", "never"],
        },
    )

    spec = next(
        row for row in app.desired_state.load().harnesses if row.name == "foo"
    )
    assert spec.args == ("-a", "never")


def test_merge_replaces_a_short_option_group() -> None:
    from mobe.kernel import merge_harness_launch_args

    assert merge_harness_launch_args(
        ("-a", "on-request"), ("-a", "never")
    ) == ("-a", "never")


def test_merge_keeps_options_that_share_a_value() -> None:
    from mobe.kernel import merge_harness_launch_args

    merged = merge_harness_launch_args(
        ("--provider", "deepseek"), ("--model", "deepseek")
    )
    assert merged == ("--model", "deepseek", "--provider", "deepseek")


def test_merge_canonicalizes_codex_short_and_long_aliases() -> None:
    from mobe.kernel import merge_harness_launch_args

    merged = merge_harness_launch_args(
        ("--ask-for-approval", "on-request"), ("-a", "never"), harness="codex"
    )
    assert merged == ("-a", "never")


@pytest.mark.parametrize("old,new", [((), ("--permission-mode", "auto")), (("--permission-mode", "auto"), ())])
@pytest.mark.parametrize("refresh", [False, True])
def test_start_keeps_out_of_band_stored_args(
    tmp_path: Path, old: tuple[str, ...], new: tuple[str, ...], refresh: bool,
) -> None:
    app = application(tmp_path)
    app.agents.create("foo", harness_args={"claude": old}, preferred_harness="claude")
    with closing(sqlite3.connect(tmp_path / "agents.sqlite3")) as database, database:
        database.execute("UPDATE agents SET harness_args = ? WHERE actor = ?", (json.dumps({"claude": list(new)}), "foo"))
    if refresh:
        app.agents.create("unrelated-refresh")
    app.handle(
        "agent.create",
        {"name": "foo", "existing": "reuse", "harness": "claude", "runtime": "headless", "cwd": "/work"},
    )
    start_headless(app, "claude", "foo")
    assert _desired_args(app, "foo") == new


@pytest.mark.parametrize("args", [("--permission-mode", "invalid-probe"), ("--permission-mode=invalid-probe",), ("--permission-mode",)])
def test_invalid_stored_permission_mode_refuses_start(tmp_path: Path, args: tuple[str, ...]) -> None:
    app = application(tmp_path)
    app.agents.create("foo", preferred_harness="claude")
    with closing(sqlite3.connect(tmp_path / "agents.sqlite3")) as database, database:
        database.execute("UPDATE agents SET harness_args = ? WHERE actor = 'foo'", (json.dumps({"claude": args}),))
    app.handle("agent.create", {"name": "foo", "existing": "reuse", "harness": "claude", "runtime": "headless", "cwd": "/work"})
    with pytest.raises(DaemonRequestError, match="harness args are invalid") as failure:
        start_headless(app, "claude", "foo")
    assert failure.value.code == "HARNESS_ARGS_INVALID"
    assert failure.value.data["issues"]
    assert not app.desired_state.load().harnesses


def test_runtime_save_does_not_overwrite_concurrent_stored_args(tmp_path: Path) -> None:
    app = application(tmp_path)
    app.agents.create("foo", preferred_harness="claude")
    for mode in ("auto", "default", "plan", "acceptEdits", "auto"):
        with closing(sqlite3.connect(tmp_path / "agents.sqlite3")) as database, database:
            database.execute("UPDATE agents SET harness_args = ? WHERE actor = 'foo'", (json.dumps({"claude": ["--permission-mode", mode]}),))
        app.agents.record_session("foo", harness="claude", session_id="concurrent-session")
        start_headless(app, "claude", "foo")
        assert _desired_args(app, "foo") == ("--permission-mode", mode)
        app.handle("down", {"target": "foo"})


def test_the_stop_remedy_named_for_an_id_address_stops_the_running_agent(
    tmp_path: Path,
) -> None:
    """A refusal raised without a record name names the ``a.`` id; that command must work."""

    from mobe.core.domain.cells.kinds.agent.state.liveness import AgentAlreadyRunning

    app = application(tmp_path)
    start_headless(app, "pi", "foo")
    agent = app.agents.require("foo")
    binding = app._agent_liveness.binding(address(app, "foo"))  # type: ignore[union-attr]
    assert binding is not None

    refusal = AgentAlreadyRunning(address(app, "foo"), binding, "claude")

    assert f"run 'mobe agent stop {agent.agent_id}'" in str(refusal)
    result = app.handle(
        "down", {"all": False, "agentsOnly": True, "target": agent.agent_id}
    )
    assert result["removed"] == ["pi:foo"]
    assert app.desired_state.load().harnesses == ()
    assert app._agent_liveness.binding(address(app, "foo")) is None  # type: ignore[union-attr]
    assert start_headless(app, "claude", "foo")["ok"] is True


def test_an_adapter_down_never_stops_an_agent_named_by_its_id(tmp_path: Path) -> None:
    """``down`` resolves an ``a.`` id only for harness targets; a Lark adapter down
    naming that id matches no adapter and leaves the agent's worker running."""

    app = application(tmp_path)
    start_headless(app, "pi", "foo")
    agent = app.agents.require("foo")

    for target in (agent.agent_id, "foo"):
        result = app.handle(
            "down", {"all": False, "provider": "lark", "target": target}
        )
        assert result == {"ok": True, "removed": []}
    assert [spec.name for spec in app.desired_state.load().harnesses] == ["foo"]
    assert app._agent_liveness.binding(address(app, "foo")) is not None  # type: ignore[union-attr]
