"""Shared fixtures, producer-shaped payloads, and recording doubles for B6a controls."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mobe.core.app.application import DaemonApplication
from mobe.core.app.lifecycle_manager import (
    LifecycleKind,
    LifecycleOperation,
    LifecycleResult,
    LifecycleState,
)
from mobe.core.runtime.ports.adapter_spec import AdapterSpec
from mobe.kernel import HarnessLaunchSpec, PortAdmission, ipc_errors
from tests.daemon.ipc.contracts.agent.inventory.enumeration import (
    _START_ONLY_CODES,
    _inventory_reachable,
    _wire_af_unix,
)
from tests.identity.agents.registry.entity.support import (
    FakeSupervisor,
    _close_test_applications as _close_test_applications,
    application,
)
from tests.support.application_port import FakeMaintenancePort

CONTROL_METHODS = ("autoupdate.trigger", "down")
DOWN_PARAM_FIELDS = frozenset({"all", "agentsOnly", "target", "provider"})
SCHEDULER_BASE_KEYS = frozenset(
    {
        "running",
        "active",
        "pending",
        "nextRunAt",
        "retryAt",
        "lastTriggeredAt",
        "lastTrigger",
        "lastExitCode",
        "autoUpgradeEnabled",
        "lastSkipReason",
        "lastRun",
    }
)
SCHEDULER_AUTHORITY_KEYS = SCHEDULER_BASE_KEYS | {"lastError"}
ACCEPTED_REASON = "accepted by daemon scheduler"
REJECTED_REASON = "an update is already active or pending"
AUTOUPDATE_TRIGGER_ERRORS = frozenset(
    {
        ipc_errors.INVALID_ARGUMENT,
        ipc_errors.DAEMON_RESTORING,
        ipc_errors.DAEMON_ERROR,
    }
)
DOWN_STOP_ERRORS = frozenset(_inventory_reachable() - _START_ONLY_CODES)


def scheduler_status(
    *, include_last_error: bool = False, **overrides: Any
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "running": False,
        "active": False,
        "pending": False,
        "nextRunAt": None,
        "retryAt": None,
        "lastTriggeredAt": None,
        "lastTrigger": None,
        "lastExitCode": None,
        "autoUpgradeEnabled": None if include_last_error else False,
        "lastSkipReason": None,
        "lastRun": None,
    }
    if include_last_error:
        row["lastError"] = None
    row.update(overrides)
    return row


def params_for(method: str) -> dict[str, Any]:
    values = {
        "autoupdate.trigger": {},
        "down": {"target": "foo"},
    }
    return deepcopy(values[method])


def result_for(
    method: str,
    *,
    triggered: bool = True,
    include_last_error: bool = False,
    removed: list[str] | None = None,
) -> dict[str, Any]:
    if method == "autoupdate.trigger":
        return {
            "ok": True,
            "triggered": triggered,
            "reason": ACCEPTED_REASON if triggered else REJECTED_REASON,
            "scheduler": scheduler_status(
                include_last_error=include_last_error,
                pending=triggered,
            ),
        }
    if method == "down":
        return {"ok": True, "removed": ["pi:foo"] if removed is None else list(removed)}
    raise KeyError(method)


class FakeScheduler:
    def __init__(
        self,
        *,
        accepted: bool = True,
        include_last_error: bool = False,
        status_overrides: dict[str, Any] | None = None,
        trigger_error: BaseException | None = None,
        status_override: Any = None,
    ) -> None:
        self.accepted = accepted
        self.include_last_error = include_last_error
        self.status_overrides = dict(status_overrides or {})
        self.trigger_error = trigger_error
        self.status_override = status_override
        self.events: list[tuple[Any, ...]] = []

    def trigger(self, reason: str = "manual") -> bool:
        self.events.append(("trigger", reason))
        if self.trigger_error is not None:
            raise self.trigger_error
        return self.accepted

    def status(self) -> Any:
        self.events.append(("status",))
        if self.status_override is not None:
            return deepcopy(self.status_override)
        return scheduler_status(
            include_last_error=self.include_last_error,
            pending=self.accepted,
            **self.status_overrides,
        )

    def stop(self, *, timeout: float = 0.25) -> bool:
        del timeout
        return True


class FakeLarkClient:
    def __init__(self, *, stop_error: BaseException | None = None) -> None:
        self.stop_error = stop_error
        self.stopped: list[str] = []

    def stop(self, name: str) -> Any:
        self.stopped.append(name)
        if self.stop_error is not None:
            raise self.stop_error
        return SimpleNamespace(changed=True)


class ReadableSupervisor(FakeSupervisor):
    def __init__(self) -> None:
        super().__init__()
        self.specs: dict[tuple[str, str], Any] = {}
        self.actor = SimpleNamespace(
            read_harness=self._read_harness,
            projection=SimpleNamespace(read_launch_spec=self._read_launch_spec),
        )

    def start(self, spec: Any) -> bool:
        self.specs[(spec.harness, spec.name)] = spec
        return super().start(spec)

    def remove(self, harness: str, name: str) -> bool:
        self.specs.pop((harness, name), None)
        return super().remove(harness, name)

    def _read_launch_spec(self, harness_id: str) -> Any:
        harness, _, name = harness_id.partition(":")
        return self.specs.get((harness, name))

    def _read_harness(self, harness_id: str) -> Any:
        harness, _, name = harness_id.partition(":")
        running = self.running.get((harness, name), False)
        if not running:
            return None
        return SimpleNamespace(
            harness_id=harness_id,
            runtime=harness,
            name=name,
            running=True,
            args=(),
            model=None,
            model_provider=None,
        )


class RecordingLifecycleManager:
    def __init__(self, app: DaemonApplication) -> None:
        self._app = app
        self._results: dict[str, LifecycleResult] = {}
        self.operations: list[LifecycleOperation] = []
        self.crashed = False
        self.is_running = True
        self.last_error: str | None = None

    def submit(self, operation: LifecycleOperation) -> PortAdmission:
        self.operations.append(operation)
        projection = operation.target.harness
        spec = HarnessLaunchSpec.from_json(projection.to_payload(), "provider")
        if operation.kind is LifecycleKind.CREATE:
            self._app._bind_agent(
                operation.target.actor,
                harness=spec.harness,
                runtime="headless",
                session_id=spec.session_ref,
                cwd=spec.cwd,
                args=spec.args,
            )
            self._app.desired_state.upsert_harness(spec)
            assert self._app._harnesses is not None
            self._app._harnesses.start(spec)
            effects = ("agent.create", "agent.bind", "harness.ensure", "route.ensure")
        elif operation.kind is LifecycleKind.DEACTIVATE:
            assert self._app._harnesses is not None
            self._app._harnesses.remove(spec.harness, spec.name)
            if not operation.target.keep_intent:
                self._app.desired_state.remove_harness(spec.harness, spec.name)
            self._app._release_agent_binding(operation.target.actor)
            effects = ("harness.remove", "agent.release")
        else:
            raise AssertionError(f"unexpected lifecycle kind: {operation.kind}")
        self._results[operation.operation_id] = LifecycleResult(
            operation.operation_id,
            LifecycleState.COMPLETED,
            effects,
            (),
        )
        return PortAdmission.ACCEPTED

    def wait(self, operation_id: str, _timeout: float) -> LifecycleResult:
        return self._results[operation_id]

    def read_runtime_receipts(self) -> tuple[dict[str, Any], dict[str, Any]]:
        return {}, {}

    def drain(self, _timeout: float) -> bool:
        return True


class ProxyApp(FakeMaintenancePort):
    def __init__(
        self,
        *,
        result: Any = None,
        error: BaseException | None = None,
        scheduler_present: bool = True,
        triggered: bool = True,
        include_last_error: bool = False,
        status_override: Any = None,
    ) -> None:
        self.result = result
        self.error = error
        self.triggered = triggered
        self.include_last_error = include_last_error
        self.calls: list[tuple[str, Any]] = []
        self.down_keep_intents: list[bool] = []
        self._autoupdate = (
            FakeScheduler(
                accepted=triggered,
                include_last_error=include_last_error,
                trigger_error=error,
                status_override=status_override,
            )
            if scheduler_present
            else None
        )

    def autoupdate_trigger(self) -> Any:
        self.calls.append(("autoupdate.trigger", None))
        if self.error is not None:
            raise self.error
        if self.result is not None:
            return deepcopy(self.result)
        triggered = self._autoupdate.trigger("ipc")
        return {
            "ok": True,
            "triggered": triggered,
            "reason": ACCEPTED_REASON if triggered else REJECTED_REASON,
            "scheduler": self._autoupdate.status(),
        }

    def lifecycle_down(self, params: dict[str, Any], *, keep_intent: bool = False) -> Any:
        self.calls.append(("down", params))
        self.down_keep_intents.append(keep_intent)
        if self.error is not None:
            raise self.error
        if self.result is not None:
            return deepcopy(self.result)
        return result_for("down")


def isolated_app(
    tmp_path: Path,
    *,
    lark_client: Any = None,
) -> tuple[DaemonApplication, RecordingLifecycleManager]:
    app = application(tmp_path)
    app._harnesses = ReadableSupervisor()
    manager = RecordingLifecycleManager(app)
    app._lifecycle_manager = manager
    app._lark_client = lark_client
    return app, manager


def seed_headless_agent(
    app: DaemonApplication,
    harness: str,
    name: str,
    *,
    nickname: str | None = None,
) -> HarnessLaunchSpec:
    if app.agents.get(name) is None:
        app.agents.create(name)
    spec = HarnessLaunchSpec(
        harness=harness,
        name=name,
        headless=True,
        cwd=str(app.state_dir),
        nickname=nickname,
    )
    app.desired_state.upsert_harness(spec)
    assert app._harnesses is not None
    app._harnesses.start(spec)
    app._bind_agent(
        app.agents.uri_for(name),
        harness=harness,
        runtime="headless",
        session_id=None,
        cwd=spec.cwd,
    )
    return spec


def seed_adapter(app: DaemonApplication, name: str, provider: str = "lark") -> AdapterSpec:
    app.desired_state.set_adapter(name, True)
    return AdapterSpec(provider=provider, name=name)


__all__ = [
    "ACCEPTED_REASON",
    "AUTOUPDATE_TRIGGER_ERRORS",
    "CONTROL_METHODS",
    "DOWN_PARAM_FIELDS",
    "DOWN_STOP_ERRORS",
    "FakeLarkClient",
    "FakeScheduler",
    "ProxyApp",
    "REJECTED_REASON",
    "ReadableSupervisor",
    "RecordingLifecycleManager",
    "SCHEDULER_AUTHORITY_KEYS",
    "SCHEDULER_BASE_KEYS",
    "_close_test_applications",
    "_wire_af_unix",
    "isolated_app",
    "params_for",
    "result_for",
    "scheduler_status",
    "seed_adapter",
    "seed_headless_agent",
]
