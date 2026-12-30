"""agent_entity: routines scenarios."""

from __future__ import annotations
from pathlib import Path
import pytest
from mobe.core.app.application import DaemonRequestError
from mobe.core.domain.messaging.dispatch.matrix import meets_tier
from mobe.core.runtime.harness.capabilities import declare as _declare
from mobe.core.domain.cells.kinds.agent.runtime.capabilities import runtime_capabilities
from mobe.kernel import tier_for_model

from .support import (
    URI,
    _close_test_applications as _close_test_applications,
    _scheduled_routine,
    add_bound_routine,
    address,
    application,
    enable_routine_coordinator,
    enable_routines,
)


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


def test_destroy_completes_after_five_definite_routine_failures(tmp_path, monkeypatch):
    from mobe.error.routine import RoutinePortError

    app = application(tmp_path)
    enable_routine_coordinator(app, tmp_path)
    app.handle("agent.create", {"name": "foo"})
    add_bound_routine(app, "first", "foo")
    coordinator = app._routine_coordinator.coordinator
    failures = []

    def fail_retirement(routine):
        failures.append(routine["registrationId"])
        raise RuntimeError("injected routine retirement refusal")

    with monkeypatch.context() as fault:
        fault.setattr(coordinator, "retire_coordinator", fail_retirement)
        for _ in range(5):
            with pytest.raises(RoutinePortError, match="injected routine retirement refusal"):
                app._destroy_agent("foo")
            assert app.agents.find_destroy_plan("foo")[0].step == "2"

    preview = app.handle("agent.destroy.preview", {"name": "foo"})
    result = app.handle("agent.destroy", {"operationId": preview["operationId"]})
    assert result["destroyed"] and result["removedRoutines"] == ["first"]
    assert len(failures) == 5 and len(set(failures)) == 1
    assert app.agents.find_destroy_plan("foo") is None


@pytest.mark.parametrize("fenced", [True, False], ids=["agent-deletion", "plain-removal"])
def test_pause_failure_releases_routine_removal(tmp_path, monkeypatch, fenced):
    from mobe.core.domain.pac.interface import render_template
    from mobe.error.routine import RoutinePortError
    from tests.support.members.model_binding import configure_cells
    from tests.support.pac import TIER_LAUNCHES

    app = application(tmp_path)
    enable_routine_coordinator(app, tmp_path)
    assert configure_cells(app, monkeypatch) is not None
    app.handle("agent.create", {"name": "foo"})
    agent = app.agents.require("foo")
    app._agent_cell_registrar.settle(agent.actor)
    app.handle("agent.create", {"name": "other"})
    add_bound_routine(app, "second", "other")
    port = app._routine_coordinator
    service = app._routine_service.service
    text = (
        render_template("selfdrive", owner=agent.uri, escalate_to="user:op", tier_launches=TIER_LAUNCHES).rstrip()
        + "\nlaunch:\n  harness: claude\n  model: group/work\n"
    )
    service.add(yaml_text=text, owner="user:op")
    row = service.status(name="selfdrive")
    assert row["enabled"] and row["produces"] == agent.uri
    app._restore_done.set()
    app._cell_reconcile_barrier.open()
    pause, wait = service.pause, port.wait
    restored = []

    def fail_once(**kwargs):
        monkeypatch.setattr(service, "pause", pause)
        raise OSError("transient pause failure")

    def ensure(routine):
        restored.append(routine["name"])
        return app._ensure_added_routine_coordinator(routine)

    def bounded_wait(operation_id, *, timeout):
        return wait(operation_id, timeout=min(timeout, 3.0))

    monkeypatch.setattr(service, "pause", fail_once)
    monkeypatch.setattr(port.coordinator, "ensure_coordinator", ensure)
    monkeypatch.setattr(port, "wait", bounded_wait)
    if fenced:
        with pytest.raises(RoutinePortError, match="transient pause failure"):
            app._destroy_agent("foo")
        assert app.agents.find_destroy_plan("foo")[0].step == "2"
        assert restored == []
        assert service._projection.removal_reservation("selfdrive") is None
        assert app._destroy_agent("foo")["removedRoutines"] == ["selfdrive"]
        assert restored == []
    else:
        params = {"operationId": "remove-first", "name": "selfdrive", "actor": "user:op"}
        with pytest.raises(DaemonRequestError, match="transient pause failure"):
            app.routine_remove(params)
        assert restored == ["selfdrive"]
        assert service.status(name="selfdrive")["enabled"] is True
        assert service._projection.removal_reservation("selfdrive") is None
        assert app.handle("routine.remove", params | {"operationId": "remove-second"})["removed"]


def test_unknown_fresh_routine_removal_fences_another_attempt(tmp_path, monkeypatch):
    from threading import Event

    from mobe.core.domain.pac.routine.execution.service import RoutineServiceError
    from mobe.error.routine import RoutinePortError, RoutinePortTimeout

    app = application(tmp_path)
    enable_routine_coordinator(app, tmp_path)
    app.handle("agent.create", {"name": "foo"})
    add_bound_routine(app, "first", "foo")
    registration = app._routine_service.service.status(name="first")["registrationId"]
    port = app._routine_coordinator
    begin, wait = port.begin_remove, port.wait
    operations = []
    entered, release = Event(), Event()

    def observe_begin(**kwargs):
        operations.append(kwargs["operation_id"])
        return begin(**kwargs)

    def hold_retirement(_routine):
        if len(operations) == 1:
            raise RuntimeError("stable operation failed")
        entered.set()
        assert release.wait(10), "test did not release the reserved removal"

    def timeout_fresh(operation_id, *, timeout):
        if timeout and len(operations) >= 2 and operation_id == operations[1]:
            assert entered.wait(3)
            timeout = 0.0
        return wait(operation_id, timeout=timeout)

    monkeypatch.setattr(port, "begin_remove", observe_begin)
    monkeypatch.setattr(port, "wait", timeout_fresh)
    monkeypatch.setattr(port.coordinator, "retire_coordinator", hold_retirement)
    with pytest.raises(RoutinePortError, match="stable operation failed"):
        app._destroy_agent("foo")
    try:
        with pytest.raises(RoutinePortTimeout):
            app._destroy_agent("foo")
        with pytest.raises(RoutinePortError) as blocked:
            app._destroy_agent("foo")
        assert blocked.value.code == "ROUTINE_COORDINATOR_BUSY"
        with pytest.raises(RoutineServiceError) as reserved:
            port.coordinator.routines.reserve_remove(
                name="first", reservation_id="other-attempt", enforce_last=False, expected_registration_id=registration,
            )
        assert reserved.value.code == "ROUTINE_BUSY"
        assert len(operations) == len(set(operations)) == 3
        assert app.agents.current("foo") is not None
        assert app.agents.find_destroy_plan("foo")[0].step == "2"
    finally:
        release.set()
    assert wait(operations[1], timeout=5.0)["removed"] is True
    assert app._destroy_agent("foo")["destroyed"] is True


def test_agent_create_reuse_and_restart_preserve_home_and_zero_routines(
    tmp_path: Path,
) -> None:
    app = application(tmp_path)
    enable_routines(app, tmp_path)

    created = app.handle(
        "agent.create",
        {
            "name": "foo",
            "capabilities": {"interactive": True},
        },
    )
    first = app.handle("routine.list", {"actor": "user:op"})["routines"]
    agent = app.agents.require("foo")
    receipt = app._agent_registry.home_receipt("foo")
    assert receipt.status == "ready" and receipt.entity_token == agent.entity_token
    assert Path(receipt.path) == tmp_path / "agents" / "foo"
    registered_cell = app._cell_runtime.lookup(agent.cell_id)
    assert registered_cell is not None
    reused = app.handle("agent.create", {"name": "foo", "existing": "reuse"})
    second = app.handle("routine.list", {"actor": "user:op"})["routines"]

    assert created["created"] is True
    assert reused["created"] is False
    assert created["agent"]["agentId"] == reused["agent"]["agentId"] == agent.agent_id
    assert reused["agent"]["uri"] == agent.uri
    assert app._agent_registry.home_receipt("foo") == receipt
    assert app._cell_runtime.lookup(app.agents.require("foo").cell_id) == registered_cell
    assert first == second == []
    listed = app.handle("agent.list", {})
    assert listed["agentsWithoutRoutine"] == [agent.uri]

    assert app._routine_service is not None
    app._routine_service.close()
    app._routine_service = None
    restarted = application(tmp_path)
    enable_routines(restarted, tmp_path)
    assert restarted.handle("routine.list", {"actor": "user:op"})["routines"] == []
    assert restarted._agent_registry.home_receipt("foo") == receipt


def test_pac_lifecycle_agent_creation_seam_gets_no_default_routine(
    tmp_path: Path,
) -> None:
    app = application(tmp_path)
    enable_routines(app, tmp_path)

    worker = app.agents.create("wf-example-worker")

    assert worker.actor == "wf-example-worker"
    assert app.handle("routine.list", {"actor": "user:op"})["routines"] == []


def test_agent_create_succeeds_when_routine_service_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = application(tmp_path)
    enable_routines(app, tmp_path)

    def unexpected(*args, **kwargs):
        pytest.fail("agent creation accessed the routine service")

    assert app._routine_service is not None
    monkeypatch.setattr(app._routine_service, "list", unexpected)
    monkeypatch.setattr(app._routine_service, "add", unexpected)
    result = app.handle("agent.create", {"name": "foo"})
    assert result["created"] and "routineWarning" not in result
    assert app._agent_registry.home_receipt("foo").status == "ready"


def test_routine_set_keeps_name_and_binding_and_is_atomic_on_failure(
    tmp_path: Path,
) -> None:
    app = application(tmp_path)
    enable_routines(app, tmp_path)
    app.handle("agent.create", {"name": "foo"})
    name = add_bound_routine(app, "first", "foo")

    changed = app.handle(
        "routine.set",
        {
            "name": name,
            "yaml": _scheduled_routine(
                name, address(app, "foo"), interval="30m", task="new scheduled task"
            ),
            "actor": "user:op",
        },
    )
    after = app.handle("routine.status", {"name": name, "actor": "user:op"})
    assert changed["name"] == name
    assert after["actor"] == address(app, "foo")
    assert after["actorOwnership"] == "borrowed"
    from mobe.core.domain.pac.routine.storage.store import RoutineStore
    import yaml

    store = RoutineStore(tmp_path / "routines.sqlite3")
    try:
        snapshot = store.snapshot(name)
        assert snapshot is not None
        document = yaml.safe_load(snapshot.routine.yaml_text)
    finally:
        store.close()
    assert document["schedule"] == {"interval": "30m"}
    assert document["task"] == "new scheduled task"

    with pytest.raises(DaemonRequestError) as failure:
        app.handle(
            "routine.set",
            {
                "name": name,
                "yaml": _scheduled_routine(
                    name, address(app, "foo"), interval="1s", task="bad"
                ),
                "actor": "user:op",
            },
        )
    assert failure.value.code == "ROUTINE_SCHEMA_ERROR"
    assert app.handle("routine.status", {"name": name, "actor": "user:op"}) == after


@pytest.mark.parametrize("model,tier", [
    ("gpt-5.6-luna", "fast"), ("gpt-5.6-sol", "strong"), ("k3", "strong"),
    ("fable", "super"), ("gpt-6-astra", "super"),
    ("unknown-model", None), (None, None),
])
def test_capmx_highest_tier_and_unknown(model, tier):
    assert tier_for_model(model) == tier
    assert meets_tier("super", "strong")
    assert not meets_tier("fast", "strong")
    assert not meets_tier(None, "fast")


def test_agent_list_reports_shared_credential_divergence(tmp_path: Path) -> None:
    app = application(tmp_path)
    personality = tmp_path / "personality"
    native = personality / "native" / "codex"
    native.mkdir(parents=True)
    (native / "config.toml").write_text(
        'cli_auth_credentials_store = "file"\n', encoding="utf-8"
    )
    work = tmp_path / "work"
    work.mkdir()
    target = tmp_path / "shared-auth"
    target.write_text("SYNTHETIC_SHARED_AUTH_NOT_A_SECRET\n", encoding="utf-8")
    target.chmod(0o600)
    app.agents.create(
        "shared-worker",
        cwd=str(work),
        config={
            "sources": [{"path": str(personality), "required": True}],
            "discovery": "explicit-only",
            "sharedCredentials": {"codex": str(target)},
        },
    )
    receipt = app._agent_registry.ensure_home("shared-worker")
    credential = Path(receipt.path) / "secrets" / "native" / "codex" / "auth.json"
    credential.parent.mkdir(parents=True, mode=0o700)
    credential.parent.parent.chmod(0o700)
    credential.parent.chmod(0o700)
    credential.symlink_to(target)

    ready = app.handle("agent.list", {})["agents"][0]["sharedCredentials"][0]
    assert ready["status"] == "ready"
    assert ready["authMode"] == "native-shared-link"

    credential.unlink()
    credential.write_text("SYNTHETIC_DIVERGED_COPY\n", encoding="utf-8")
    credential.chmod(0o600)
    diverged = app.handle("agent.list", {})["agents"][0]["sharedCredentials"][0]
    assert diverged["status"] == "error"
    assert diverged["code"] == "SHARED_CREDENTIAL_DIVERGED"


def test_capmx_codex_interactive_sends_and_injects_natively():
    # WP5-B (rulings 57/65/77): interactive codex mounts the mobe
    # MCP under on-request approvals, so proactive send and tool injection
    # are native rather than unsupported.
    caps = runtime_capabilities(
        "codex", model="gpt-5.6-sol", declare=_declare
    )
    assert caps["proactive_send"] is True
    assert caps["tool_injection"] is True


def test_capmx_unknown_session_harness_preserves_unknown_support():
    caps = runtime_capabilities("protocol-negative", declare=_declare)
    assert caps["interactive"] is False
    assert caps["harness"] == "protocol-negative"
    assert caps["tier"] is None
    assert caps["proactive_send"] is None
    assert caps["tool_injection"] is None


def test_capmx_application_supplies_native_capability_declarer(tmp_path, monkeypatch):
    from mobe.core.runtime.harness import capabilities as capability_provider

    native_declare = capability_provider.declare
    calls = []

    def record_declare(harness):
        calls.append(harness)
        return native_declare(harness)

    monkeypatch.setattr(capability_provider, "declare", record_declare)
    app = application(tmp_path)
    agent = app._ensure_agent(
        URI, harness="pi",
        args=("--provider", "kimi-coding", "--model", "k3"),
    )

    assert calls == ["pi"]
    assert agent is not None
    assert agent.capabilities["provider"] == "kimi-coding"
    assert agent.capabilities["model"] == "k3"
    assert agent.capabilities["tier"] == "strong"
    assert agent.capabilities["proactive_send"] is True
    assert agent.capabilities["tool_injection"] is True


def test_capmx_application_declaration_failure_does_not_create_identity(tmp_path, monkeypatch):
    from mobe.core.runtime.harness import capabilities as capability_provider

    error = RuntimeError("synthetic capability declaration failure")

    def fail_declare(harness):
        raise error

    monkeypatch.setattr(capability_provider, "declare", fail_declare)
    app = application(tmp_path)

    with pytest.raises(RuntimeError, match="synthetic capability declaration failure") as failure:
        app._ensure_agent(URI, harness="pi")

    assert failure.value is error
    assert app.agents.get("foo") is None


def test_capmx_capabilities_are_json_not_stringified(tmp_path):
    app = application(tmp_path)
    caps = {"interactive": False, "tier": None, "updated_at_ms": 12,
            "nested": {"tools": ["send", True]}}
    app.handle("agent.create", {"name": "foo", "capabilities": caps})
    assert app.agents.require("foo").capabilities == caps
    from mobe.core.domain.cells.kinds.agent import normalize_capabilities, AgentError
    for invalid in ({"bad": object()}, {"bad": float("nan")}, {1: "bad"}):
        with pytest.raises(AgentError):
            normalize_capabilities(invalid)
