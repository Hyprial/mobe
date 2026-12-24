"""B6a ``down`` routine-retire, membership-effect, ordering and error tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.app.application.onboarding import _OnboardingAssemblyMixin
from mobe.core.app.application.onboarding.bootstrap.dispatcher import (
    ACCOUNT_REQUIRED,
    WIRE_POLICY,
    BootstrapDispatcher,
)
from mobe.core.app.composition.cells.reconcile import AppMemberEffectPort
from mobe.core.app.composition.events import DomainCommandError
from mobe.core.app.lifecycle.lifecycle_coordinator import (
    LifecycleReservationOutcomeUnknown,
)
from mobe.core.domain.cells.reconcile import (
    DesiredMemberSpec,
    DictLocalMemberFacts,
    MemberEffectAction,
    MemberEffectIntent,
    ReconcileFence,
    ReconcileMemberKey,
)
from mobe.core.domain.cells.reconcile.policy import MemberLaunchPolicies
from mobe.kernel import DaemonRequestError, PortAdmission, ipc_errors
from tests.daemon.ipc.contracts.agent.inventory.enumeration import _TerminalManager
from tests.daemon.onboarding.wire.wire_support import OwnerlessHome, gateway_options

from .support import (
    DOWN_STOP_ERRORS,
    FakeLarkClient,
    _close_test_applications as _close_test_applications,
    _wire_af_unix,
    isolated_app,
    seed_adapter,
    seed_headless_agent,
)
from tests.support.runtime._tmp import short_tmp_path as short_tmp_path


class _RefusingManager:
    def __init__(self, *, crashed: bool) -> None:
        self.crashed = crashed

    def submit(self, _operation: Any) -> PortAdmission:
        return PortAdmission.OVERLOADED

    def wait(self, _operation_id: str, _timeout: float) -> Any:
        raise AssertionError("wait must not run after refused admission")

    def drain(self, _timeout: float) -> bool:
        return True


class _UnknownOutcomeManager:
    crashed = False

    def submit(self, operation: Any) -> PortAdmission:
        raise LifecycleReservationOutcomeUnknown(operation.operation_id)

    def wait(self, _operation_id: str, _timeout: float) -> Any:
        raise AssertionError("wait must not run on unknown reservation")

    def drain(self, _timeout: float) -> bool:
        return True


class _TimeoutWaitManager:
    crashed = False

    def submit(self, _operation: Any) -> PortAdmission:
        return PortAdmission.ACCEPTED

    def wait(self, _operation_id: str, _timeout: float) -> Any:
        raise TimeoutError("deadline expired")

    def drain(self, _timeout: float) -> bool:
        return True


@pytest.mark.parametrize("spelling", ["name", "id"])
def test_routine_retire_calls_down_and_deactivates_owned_coordinator(
    tmp_path: Path, spelling: str
) -> None:
    app, manager = isolated_app(tmp_path)
    marker = app._routine_coordinator_marker("duty", "reg-1")
    seed_headless_agent(app, "pi", "coord", nickname=marker)
    agent = app.agents.require("coord")
    official = f"agent:{app.owner}:{app.node_id}:{agent.agent_id}"
    produces = agent.uri if spelling == "name" else official

    result = app._retire_routine_coordinator(
        {"name": "duty", "registrationId": "reg-1", "produces": produces}
    )

    assert result == {"actor": official, "retired": True, "changed": True}
    assert app.desired_state.load().harnesses == ()
    assert app._agent_liveness.binding(agent.uri) is None
    assert len(manager.operations) == 1
    assert manager.operations[0].target.keep_intent is False


def test_routine_retire_corrupt_schema_uses_marker_and_calls_down(
    tmp_path: Path,
) -> None:
    app, manager = isolated_app(tmp_path)
    marker = app._routine_coordinator_marker("duty", None)
    seed_headless_agent(app, "pi", "coord", nickname=marker)
    agent = app.agents.require("coord")

    result = app._retire_routine_coordinator(
        {
            "name": "duty",
            "produces": "not-an-agent",
            "schemaError": "produces must be canonical",
        }
    )

    assert result == {
        "actor": f"agent:{app.owner}:{app.node_id}:{agent.agent_id}",
        "retired": True,
        "changed": True,
    }
    assert app.desired_state.load().harnesses == ()
    assert len(manager.operations) == 1


def test_routine_coordinator_mismatch_rolls_back_via_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, manager = isolated_app(tmp_path)
    expected = app.agents.create("coord")
    other = app.agents.create("other")
    expected_uri = f"agent:{app.owner}:{app.node_id}:{expected.agent_id}"

    def fake_launch(_method: str, params: dict[str, Any]) -> dict[str, Any]:
        seed_headless_agent(app, str(params["provider"]), str(params["name"]))
        return {"ok": True, "actor": other.uri}

    monkeypatch.setattr(app, "_ipc_lifecycle_start", fake_launch)

    with pytest.raises(DaemonRequestError) as caught:
        app._ensure_routine_coordinator_from_specs(
            {
                "name": "duty",
                "produces": expected_uri,
                "launch": {"harness": "pi", "model": "fixture"},
            },
            recovering=False,
            specs=(),
            adapters=(),
        )

    assert caught.value.code == "ROUTINE_COORDINATOR_IDENTITY_MISMATCH"
    assert app.desired_state.load().harnesses == ()
    assert len(manager.operations) == 1
    assert manager.operations[0].target.agent_name == "coord"


def test_membership_effect_own_down_stop_and_restart_keep_intent_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, manager = isolated_app(tmp_path)
    seed_headless_agent(app, "claude", "foo")
    agent = app.agents.require("foo")
    app._cell_member_policies = MemberLaunchPolicies()
    port = AppMemberEffectPort(app, facts_port=DictLocalMemberFacts({}))
    fence = ReconcileFence(
        cell_id="cell-1",
        epoch="epoch-1",
        revision=1,
        member=agent.uri,
    )
    events: list[tuple[str, Any]] = []
    real_down = app.lifecycle_down

    def recorded_down(params: dict[str, Any], *, keep_intent: bool = False) -> Any:
        events.append(("down", dict(params), keep_intent))
        return real_down(params, keep_intent=keep_intent)

    def fake_start(_method: str, params: dict[str, Any]) -> dict[str, Any]:
        events.append(("start", dict(params)))
        assert [spec.name for spec in app.desired_state.load().harnesses] == ["foo"]
        seed_headless_agent(app, "claude", "foo")
        return {"ok": True}

    monkeypatch.setattr(app, "lifecycle_down", recorded_down)
    monkeypatch.setattr(app, "_ipc_lifecycle_start", fake_start)

    try:
        apply_intent = MemberEffectIntent(
            fence=fence,
            agent_id=agent.agent_id,
            action=MemberEffectAction.POLICY_APPLY,
            attempt_id="attempt-apply",
            spec=DesiredMemberSpec(
                key=ReconcileMemberKey(agent.agent_id, agent.uri),
                role="worker",
                harness="claude",
                model=None,
                model_vendor=None,
                cwd=str(tmp_path),
                command=(),
                args=(),
                approval=None,
                env_ref=None,
                config_digest="digest-1",
            ),
        )
        apply_result = port._execute_intent(apply_intent)
        assert apply_result.succeeded is True
        assert [item[0] for item in events] == ["down", "start"]
        assert events[0] == (
            "down",
            {"target": "foo", "provider": "claude", "agentsOnly": True},
            True,
        )
        assert manager.operations[-1].target.keep_intent is True

        stop_intent = MemberEffectIntent(
            fence=fence,
            agent_id=agent.agent_id,
            action=MemberEffectAction.STOP,
            attempt_id="attempt-stop",
            spec=None,
        )
        stop_result = port._execute_intent(stop_intent)
        assert stop_result.succeeded is True
        assert events[-1] == (
            "down",
            {"target": "foo", "provider": "claude", "agentsOnly": True},
            False,
        )
        assert manager.operations[-1].target.keep_intent is False
        assert app.desired_state.load().harnesses == ()
    finally:
        port.close()


def test_serving_down_check_ordering_restore_desired_state_then_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _manager = isolated_app(tmp_path)
    loads: list[str] = []
    real_load = app.desired_state.load

    def tracked_load() -> Any:
        loads.append("load")
        return real_load()

    monkeypatch.setattr(app.desired_state, "load", tracked_load)

    app._restore_done.clear()
    try:
        with pytest.raises(DaemonRequestError) as restoring:
            app.handle("down", {})
    finally:
        app._restore_done.set()
    assert restoring.value.code == ipc_errors.DAEMON_RESTORING
    assert loads == []

    for bad_target in (None, "", 123, True, []):
        loads.clear()
        with pytest.raises(DaemonRequestError) as invalid:
            app.handle("down", {"target": bad_target})
        assert invalid.value.code == ipc_errors.INVALID_ARGUMENT
        assert str(invalid.value) == "target must be a non-empty string"
        assert invalid.value.data is None
        assert loads == ["load"]


class _BootstrapApp(_OnboardingAssemblyMixin):
    pass


def test_bootstrap_refuses_down_with_account_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = OwnerlessHome()
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    monkeypatch.setenv("MOBE_HOME", str(home.home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(home.state))
    admitted = BootstrapDispatcher.admit(
        app=_BootstrapApp(),
        home=home.home,
        state_dir=home.state,
        socket_path=home.socket,
        policy=WIRE_POLICY,
        gateway_options=gateway_options(),
    )
    try:
        with pytest.raises(DaemonRequestError) as caught:
            admitted.call("down", {"target": "foo"})
        assert caught.value.code == ACCOUNT_REQUIRED
        assert caught.value.data == {
            "reason": ACCOUNT_REQUIRED,
            "phase": "bootstrap",
            "method": "down",
        }
    finally:
        admitted.close()
        home.cleanup()


def test_serving_down_preserves_lifecycle_and_adapter_errors(tmp_path: Path) -> None:
    app, _manager = isolated_app(tmp_path)
    seed_headless_agent(app, "pi", "foo")

    app._lifecycle_manager = None
    with pytest.raises(DaemonRequestError) as unavailable:
        app.handle("down", {"target": "foo"})
    assert unavailable.value.code == ipc_errors.LIFECYCLE_MANAGER_UNAVAILABLE
    assert unavailable.value.data is None

    app._lifecycle_manager = _RefusingManager(crashed=True)
    with pytest.raises(DaemonRequestError) as crashed:
        app.handle("down", {"target": "foo"})
    assert crashed.value.code == ipc_errors.LIFECYCLE_MANAGER_UNAVAILABLE

    app._lifecycle_manager = _RefusingManager(crashed=False)
    with pytest.raises(DaemonRequestError) as refused:
        app.handle("down", {"target": "foo"})
    assert refused.value.code == ipc_errors.DAEMON_START_FAILED

    app._lifecycle_manager = _UnknownOutcomeManager()
    with pytest.raises(DaemonRequestError) as unknown:
        app.handle("down", {"target": "foo"})
    assert unknown.value.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert set(unknown.value.data or {}) == {"operationId"}
    assert str(unknown.value.data["operationId"]).startswith("lifecycle-down:")

    app._lifecycle_manager = _TimeoutWaitManager()
    with pytest.raises(DaemonRequestError) as unsettled:
        app.handle("down", {"target": "foo"})
    assert unsettled.value.code == ipc_errors.LIFECYCLE_OPERATION_UNSETTLED

    for code in (
        ipc_errors.LIFECYCLE_OPERATION_TIMEOUT,
        ipc_errors.PORT_CLOSING,
        ipc_errors.PORT_OVERLOADED,
        ipc_errors.LIFECYCLE_DOMAIN_FAILED,
        ipc_errors.LIFECYCLE_COMPENSATION_TIMEOUT,
        ipc_errors.DOMAIN_COMMAND_TIMEOUT,
    ):
        app._lifecycle_manager = _TerminalManager(code)
        with pytest.raises(DaemonRequestError) as terminal:
            app.handle("down", {"target": "foo"})
        assert terminal.value.code == code
        assert terminal.value.data is None

    adapter_error = DomainCommandError(ipc_errors.PORT_OVERLOADED, "lark overloaded")
    app._lark_client = FakeLarkClient(stop_error=adapter_error)
    seed_adapter(app, "main")
    with pytest.raises(DomainCommandError) as adapter_caught:
        app.handle("down", {"all": True})
    assert adapter_caught.value is adapter_error


@pytest.mark.parametrize(
    "error_code",
    sorted(DOWN_STOP_ERRORS - {ipc_errors.SUBMIT_OUTCOME_UNKNOWN}),
)
def test_registry_down_preserves_every_reachable_stop_code(
    tmp_path: Path, error_code: str
) -> None:
    app, _manager = isolated_app(tmp_path)
    seed_headless_agent(app, "pi", "foo")
    app._lifecycle_manager = _TerminalManager(error_code)

    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, "down", {"target": "foo"})
    assert caught.value.code == error_code
    assert caught.value.data is None


def test_registry_down_preserves_unknown_reservation_and_invalid_argument(
    tmp_path: Path,
) -> None:
    app, _manager = isolated_app(tmp_path)
    seed_headless_agent(app, "pi", "foo")
    app._lifecycle_manager = _UnknownOutcomeManager()

    with pytest.raises(DaemonRequestError) as unknown:
        METHOD_REGISTRY.invoke(app, "down", {"target": "foo"})
    assert unknown.value.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert set(unknown.value.data or {}) == {"operationId"}
    assert str(unknown.value.data["operationId"]).startswith("lifecycle-down:")

    with pytest.raises(DaemonRequestError) as missing_target:
        METHOD_REGISTRY.invoke(app, "down", {})
    assert missing_target.value.code == ipc_errors.INVALID_ARGUMENT
    assert str(missing_target.value) == "target must be a non-empty string"

    with pytest.raises(DaemonRequestError) as non_object:
        METHOD_REGISTRY.invoke(app, "down", cast(Any, []))
    assert non_object.value.code == ipc_errors.INVALID_ARGUMENT


def test_registry_down_passes_through_raw_adapter_error_and_matches_wire(
    tmp_path: Path,
) -> None:
    adapter_error = DomainCommandError(ipc_errors.PORT_OVERLOADED, "lark overloaded")
    app, _manager = isolated_app(
        tmp_path, lark_client=FakeLarkClient(stop_error=adapter_error)
    )
    seed_adapter(app, "main")

    with pytest.raises(DomainCommandError) as caught:
        METHOD_REGISTRY.invoke(app, "down", {"all": True})
    assert caught.value is adapter_error

    response = _wire_af_unix(app, "down", {"all": True})
    assert response["error"] == {
        "code": ipc_errors.PORT_OVERLOADED,
        "message": "lark overloaded",
    }
