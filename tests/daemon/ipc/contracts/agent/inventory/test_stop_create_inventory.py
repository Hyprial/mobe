"""agent.stop / agent.create: declaration exactness, survival and probes.

``USER_AGENT_IMMUTABLE`` is declared on agent.stop but outside the
enumeration: the catalog dispatcher raises it before the stop walk (UA1b).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import HarnessLaunchSpec
from tests.support.members.model_binding import bind_launch

from .enumeration import (
    _CREATE_METHOD,
    _EXCLUSIONS,
    _INVENTORY,
    _STOP_METHOD,
    _START_ONLY_CODES,
    _STOP_ONLY_CODES,
    _TerminalManager,
    _application,
    _declared_codes,
    _desired_harness,
    _inventory_reachable,
    _wire_af_unix,
    scan_candidates,
)


@pytest.mark.parametrize("members", [("author", "editor"), ("worker", "editor")])
@pytest.mark.parametrize("prior_stop", [False, True])
def test_destroy_retires_the_agents_members_only(
    app, pinned_binary, lifecycle_host, tmp_path, members, prior_stop
):
    from tests.daemon.harnesses.actors.authority.support import _Process
    from tests.identity.agents.registry.entity.support import enable_routines

    enable_routines(app, app.state_dir)
    processes = {}

    def launch(spec):
        processes[spec.member] = _Process()
        return processes[spec.member]

    lifecycle_host(launch)
    app._inbox.pending_messages = lambda actor: ()
    worker = app.agents.create("worker")
    sibling = app.agents.create("worker-extra")
    addresses = {}
    for agent, member in [(worker, member) for member in members] + [(sibling, "other")]:
        directory = tmp_path / member
        directory.mkdir()
        bind_launch(app, HarnessLaunchSpec("pi", agent.actor, member=member))
        response = _wire_af_unix(app, "agent.start", {
            "name": agent.actor, "member": member, "harness": "pi",
            "cwd": str(directory), "approve": True,
        })
        assert response.get("result", {}).get("running") is True, response
        row = next(r for r in app.desired_state.load().harnesses if r.member == member)
        actor = app._canonical_harness_uri(row.name, row)
        addresses[member] = actor
        assert app._routes.owners(actor)
        assert app._agent_liveness.binding(actor) is not None

    if prior_stop:
        assert app.handle("agent.stop", {"name": worker.actor})["ok"]
    preview = app.handle("agent.destroy.preview", {"name": worker.actor})
    assert all(processes[member].running is not prior_stop for member in members)
    assert processes["other"].running
    result = app.handle("agent.destroy", {"operationId": preview["operationId"]})
    assert result["destroyed"] and app.agents.get(worker.actor) is None
    assert {k: p.stops for k, p in processes.items()} == {**dict.fromkeys(members, 1), "other": 0}
    assert len(result["stopped"]) == (0 if prior_stop else len(members))
    for member in members:
        assert not app._routes.owners(addresses[member])
        assert app._agent_liveness.binding(addresses[member]) is None
    assert app._routes.owners(addresses["other"])
    assert app._agent_liveness.binding(addresses["other"]) is not None
    assert [(r.name, r.member) for r in app.desired_state.load().harnesses] == [(sibling.actor, "other")]


def test_destroy_member_respects_owner_incarnation_and_runtime_replacement(app, monkeypatch):
    from mobe.identity import RUNTIME_HEADLESS
    from mobe.kernel import HarnessLaunchSpec

    worker = app.agents.create("worker")
    owned = HarnessLaunchSpec("pi", worker.actor, True, member="author")
    foreign = HarnessLaunchSpec("pi", worker.actor, True, member="other", pinned_owner="elsewhere")
    for spec in (owned, foreign):
        app.desired_state.upsert_harness(spec)
    operations = []
    monkeypatch.setattr(app, "_run_lifecycle_operation", operations.append)
    app._stop_agent_runtime(worker.uri, keep=("codex", RUNTIME_HEADLESS))
    assert operations == []
    app._stop_agent_runtime(worker.uri, keep=None)
    operation, = operations
    assert operation.target.actor == app._canonical_harness_uri(worker.actor, owned)
    assert operation.target.expected_entity_token == worker.entity_token


def test_member_stop_refusal_keeps_agent_and_requires_a_new_preview(
    app, pinned_binary, lifecycle_host, tmp_path, monkeypatch
):
    from mobe.kernel import DaemonRequestError
    from tests.daemon.harnesses.actors.authority.support import _Process
    from tests.identity.agents.registry.entity.support import enable_routines

    enable_routines(app, app.state_dir)
    processes = {}

    def launch(spec):
        processes[spec.member] = _Process()
        return processes[spec.member]

    lifecycle_host(launch)
    app._inbox.pending_messages = lambda actor: ()
    worker = app.agents.create("worker")
    for member in ("author", "editor"):
        bind_launch(app, HarnessLaunchSpec("pi", worker.actor, member=member))
        response = _wire_af_unix(app, "agent.start", {
            "name": worker.actor, "member": member, "harness": "pi",
            "cwd": str(tmp_path), "approve": True,
        })
        assert response.get("result", {}).get("running") is True, response

    original = app._run_lifecycle_operation
    calls = []

    def refuse_second(operation):
        calls.append(operation.target.actor)
        if len(calls) == 2:
            raise DaemonRequestError("SUBMIT_OUTCOME_UNKNOWN", "test refusal")
        return original(operation)

    monkeypatch.setattr(app, "_run_lifecycle_operation", refuse_second)
    preview = app.handle("agent.destroy.preview", {"name": worker.actor})
    for _ in range(2):
        with pytest.raises(DaemonRequestError) as failure:
            app.handle("agent.destroy", {"operationId": preview["operationId"]})
        assert failure.value.code == "SUBMIT_OUTCOME_UNKNOWN"
    assert len(calls) == 2
    assert sorted(process.stops for process in processes.values()) == [0, 1]
    assert app.agents.require(worker.actor).entity_token == worker.entity_token
    assert not app._routes.owners(calls[0])
    assert app._routes.owners(calls[1])
    renewed = app.handle("agent.destroy.preview", {"name": worker.actor})
    assert app.handle("agent.destroy", {"operationId": renewed["operationId"]})["destroyed"]
    assert len(calls) == 3 and calls[1] == calls[2]
    assert all(process.stops == 1 for process in processes.values())
    assert app.desired_state.load().harnesses == ()


def test_inventory_covers_the_stop_declaration_exactly() -> None:
    declared = _declared_codes(_STOP_METHOD)
    reachable = _inventory_reachable() - _START_ONLY_CODES
    missing = reachable - declared
    assert not missing, f"reachable codes not declared on {_STOP_METHOD}: {sorted(missing)}"
    undeclared_only = declared - reachable - {
        "CALLER_NOT_AUTHORIZED",
        "TARGET_NOT_AUTHORIZED",
        "DAEMON_ERROR",
        "USER_AGENT_IMMUTABLE",
    }
    assert not undeclared_only, (
        f"{_STOP_METHOD} declares codes outside the enumeration: "
        f"{sorted(undeclared_only)}"
    )


def test_stop_carries_only_the_reservation_unknown_data() -> None:
    spec = METHOD_REGISTRY.get(_STOP_METHOD).spec
    declared = {error.code: error for error in spec.errors}
    for fact in _INVENTORY:
        if (
            fact.code not in declared
            or fact.code in _EXCLUSIONS
            or fact.code in _START_ONLY_CODES
        ):
            continue
        error = declared[fact.code]
        if fact.data == "none":
            assert error.data_schema is None, fact.code
        else:
            assert error.data_schema is not None, fact.code
            assert set(error.data_schema["required"]) == {"operationId"}, fact.code


def test_create_declares_the_domain_tail() -> None:
    declared = _declared_codes(_CREATE_METHOD)
    reachable = _inventory_reachable() - _STOP_ONLY_CODES - _START_ONLY_CODES
    missing = reachable - declared
    assert not missing, f"create is missing its domain tail: {sorted(missing)}"


def test_guard_every_producer_literal_is_inventory_or_excluded() -> None:
    candidates = scan_candidates()
    assert candidates, "the producer scan found no error codes"
    inventoried = {fact.code for fact in _INVENTORY} | set(_EXCLUSIONS)
    unknown = {
        code: sorted(modules)
        for code, modules in candidates.items()
        if code not in inventoried
    }
    assert not unknown, (
        "New producer code literal(s) are neither declared nor excluded; "
        f"extend _INVENTORY or _EXCLUSIONS with a recorded decision: {unknown}"
    )


def _stop_params() -> dict:
    return {"name": "alpha"}


def _assert_stop_survives(app, error_code: str) -> None:
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    app._lifecycle_manager = _TerminalManager(error_code)
    with pytest.raises(Exception) as legacy:
        app.lifecycle_down(
            {"target": "alpha", "all": False, "agentsOnly": True}
        )
    assert getattr(legacy.value, "code", None) == error_code, (
        f"legacy down erased {error_code}: {legacy.value}"
    )

    app._lifecycle_manager = _TerminalManager(error_code)
    with pytest.raises(Exception) as routed:
        METHOD_REGISTRY.invoke(app, "agent.stop", _stop_params())
    assert routed.value.code == error_code, (
        f"registry erased {error_code}: {routed.value}"
    )
    assert routed.value.data is None, error_code

    app._lifecycle_manager = _TerminalManager(error_code)
    with pytest.raises(Exception) as ipc:
        app.handle("agent.stop", _stop_params())
    assert ipc.value.code == routed.value.code, error_code
    assert ipc.value.data == routed.value.data, error_code


@pytest.mark.parametrize(
    "error_code",
    sorted(_inventory_reachable() - _START_ONLY_CODES - {"SUBMIT_OUTCOME_UNKNOWN"}),
)
def test_every_reachable_stop_code_survives_legacy_registry_and_ipc(
    app, error_code: str
) -> None:
    _desired_harness(app)
    _assert_stop_survives(app, error_code)


def test_reservation_outcome_unknown_survives_with_its_operation_id(app) -> None:
    from mobe.core.app.lifecycle.lifecycle_coordinator import (
        LifecycleReservationOutcomeUnknown,
    )
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    class _UnknownManager:
        crashed = False

        def submit(self, operation):
            raise LifecycleReservationOutcomeUnknown(operation.operation_id)

        def wait(self, _operation_id: str, _timeout: float):
            raise AssertionError("never waited; the reservation never admitted")

        def drain(self, _timeout: float) -> bool:
            return True

    _desired_harness(app)
    app._lifecycle_manager = _UnknownManager()
    with pytest.raises(Exception) as legacy:
        app.lifecycle_down({"target": "alpha", "all": False, "agentsOnly": True})
    assert legacy.value.code == "SUBMIT_OUTCOME_UNKNOWN"
    assert set(legacy.value.data) == {"operationId"}

    app._lifecycle_manager = _UnknownManager()
    with pytest.raises(Exception) as ipc:
        app.handle("agent.stop", _stop_params())
    assert ipc.value.code == "SUBMIT_OUTCOME_UNKNOWN"
    assert set(ipc.value.data) == {"operationId"}
    assert ipc.value.data["operationId"].startswith("lifecycle-down:")
    assert METHOD_REGISTRY.get("agent.stop") is not None


def test_legacy_down_preserves_what_the_enumeration_declares(app) -> None:
    """The legacy ``down`` IPC method shares the handler and the error set."""

    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    _desired_harness(app)
    sampled = ("LIFECYCLE_COMPENSATION_TIMEOUT", "DOMAIN_COMMAND_TIMEOUT")
    for error_code in sampled:
        assert error_code in _declared_codes(_STOP_METHOD)
        app._lifecycle_manager = _TerminalManager(error_code)
        with pytest.raises(Exception) as legacy:
            app.handle(
                "down", {"target": "alpha", "all": False, "agentsOnly": True}
            )
        assert legacy.value.code == error_code
        app._lifecycle_manager = _TerminalManager(error_code)
        with pytest.raises(Exception) as routed:
            METHOD_REGISTRY.invoke(app, "agent.stop", _stop_params())
        assert routed.value.code == legacy.value.code


# --- create: the domain tail survives the legacy translation -----------------


@pytest.mark.parametrize(
    "error_code",
    sorted(_inventory_reachable() - _STOP_ONLY_CODES - _START_ONLY_CODES),
)
def test_every_reachable_create_tail_code_survives_registry_and_ipc(
    app, error_code: str
) -> None:
    from mobe.core.app.composition import DomainCommandError
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    def refusing(_params):
        raise DomainCommandError(error_code, "domain owner refused the command")

    app.create_agent_with_default = refusing  # type: ignore[method-assign]
    with pytest.raises(Exception) as routed:
        METHOD_REGISTRY.invoke(app, "agent.create", {"name": "alpha"})
    assert routed.value.code == error_code, (
        f"registry erased {error_code} on agent.create"
    )
    assert routed.value.data is None
    with pytest.raises(Exception) as ipc:
        app.handle("agent.create", {"name": "alpha"})
    assert ipc.value.code == error_code
    assert ipc.value.data is None


# --- codex-daemon-request REWORK of PR #2270 ---------------------------------


def _probe_app(root: Path):
    return _application(root)


def test_reviewer_probe_create_success_preserves_durable_identity(app) -> None:
    response = _wire_af_unix(app, "agent.create", {"name": "created"})
    assert response["result"]["created"] is True
    assert app.agents.get("created") is not None


def test_reviewer_probe_create_closing_preserves_port_error(app) -> None:
    actor = app._agent_session_domains.agent
    saved = actor.submit
    actor.submit = lambda command: __import__(
        "mobe.kernel", fromlist=["PortAdmission"]
    ).PortAdmission.CLOSING
    try:
        response = _wire_af_unix(app, "agent.create", {"name": "closed"})
    finally:
        actor.submit = saved
    assert response["error"]["code"] == "PORT_CLOSING"
    assert app.agents.get("closed") is None


def test_reviewer_probe_stop_closing_preserves_admission_error(app) -> None:
    from mobe.core.app.lifecycle_manager.process import LifecycleProcessManager

    _desired_harness(app)
    manager = LifecycleProcessManager(Path(app.state_dir) / "manager.db", object(), object())
    assert manager.drain(2)
    app._lifecycle_manager = manager
    try:
        response = _wire_af_unix(app, "agent.stop", {"name": "alpha"})
    finally:
        app._lifecycle_manager = None
    assert response["error"]["code"] == "DAEMON_START_FAILED"


def test_reviewer_probe_stop_unknown_preserves_operation_id(app) -> None:
    from mobe.core.app.lifecycle.lifecycle_coordinator import (
        LifecycleReservationOutcomeUnknown,
    )

    class _AdmissionUnknown:
        crashed = False

        def submit(self, operation):
            raise LifecycleReservationOutcomeUnknown(operation.operation_id)

        def drain(self, timeout):
            return True

    _desired_harness(app)
    app._lifecycle_manager = _AdmissionUnknown()
    response = _wire_af_unix(app, "agent.stop", {"name": "alpha"})
    assert response["error"]["code"] == "SUBMIT_OUTCOME_UNKNOWN"
    assert response["error"]["data"]["operationId"].startswith("lifecycle-down:")


def test_reviewer_probe_stop_empty_desired_state_control(app) -> None:
    app.agents.create("alpha")
    response = _wire_af_unix(app, "agent.stop", {"name": "alpha"})
    assert response["result"] == {"ok": True, "removed": []}
