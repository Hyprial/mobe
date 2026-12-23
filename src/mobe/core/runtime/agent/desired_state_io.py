"""Immutable value vocabulary and port contracts for desired-state I/O."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, fields, is_dataclass
from enum import Enum, StrEnum
from typing import Protocol

from mobe.core.runtime.agent.desired_state import DesiredState
from mobe.kernel import AdmissionResult, CallCostCounters, EffectCompleted


class StateCostOrigin(StrEnum):
    IPC = "ipc"
    BACKGROUND = "background"


class DesiredStateOperation(StrEnum):
    RETIRE_LIFECYCLE_RECEIPT = "retire_lifecycle_receipt"
    CONFIRM_LIFECYCLE_RECEIPT_RETIRED = "confirm_lifecycle_receipt_retired"
    APPLY_HARNESS_LIFECYCLE = "apply_harness_lifecycle"
    RECORD_HARNESS_RESTORE_SETTLEMENT = "record_harness_restore_settlement"
    CONFIRM_HARNESS_LIFECYCLE = "confirm_harness_lifecycle"
    COMPLETE_HARNESS_LIFECYCLE = "complete_harness_lifecycle"
    RECORD_HARNESS_LIFECYCLE_FAILURE = "record_harness_lifecycle_failure"
    ROLLBACK_HARNESS_LIFECYCLE = "rollback_harness_lifecycle"
    FAIL_HARNESS_REMOVAL = "fail_harness_removal"
    MARK_HARNESS_FAILED = "mark_harness_failed"
    MARK_HARNESSES_FAILED = "mark_harnesses_failed"
    MARK_HARNESS_RUNNING = "mark_harness_running"
    UPSERT_HARNESS = "upsert_harness"
    REMOVE_ADAPTER_REGISTRATION = "remove_adapter_registration"
    RESTORE_ADAPTER_REGISTRATION = "restore_adapter_registration"
    SYNC_HARNESS_SESSION_REFS = "sync_harness_session_refs"
    SET_SERVICE_CONNECTION = "set_service_connection"
    REMOVE_SERVICE_CONNECTION = "remove_service_connection"
    SET_SERVICE_REGISTRY = "set_service_registry"


@dataclass(frozen=True, slots=True)
class DesiredStateIoRequest:
    operation_id: str
    owner_generation: int
    owner_version: int
    operation: DesiredStateOperation
    args: tuple[object, ...] = ()
    kwargs: tuple[tuple[str, object], ...] = ()
    context: object = None
    cost_origin: StateCostOrigin = StateCostOrigin.BACKGROUND

    def __post_init__(self) -> None:
        if not self.operation_id:
            raise ValueError("desired-state I/O operation_id must not be empty")
        if not isinstance(self.cost_origin, StateCostOrigin):
            raise TypeError("cost_origin must be a StateCostOrigin")
        _assert_immutable(self.args)
        _assert_immutable(self.kwargs)
        _assert_immutable(self.context)


@dataclass(frozen=True, slots=True)
class DesiredStateIoCompleted:
    request: DesiredStateIoRequest
    result: object | None
    snapshot: DesiredState
    error_code: str | None = None
    error_detail: str | None = None
    error_is_oserror: bool = False
    error_errno: int | None = None
    error_strerror: str | None = None
    error_filename: str | bytes | None = None
    error_filename2: str | bytes | None = None


class DesiredStateIoLane(Protocol):
    """Port implemented by core/app's bounded desired-state effect lane."""

    def submit(self, request: DesiredStateIoRequest) -> AdmissionResult: ...

    def acknowledge(self, request: DesiredStateIoRequest) -> bool: ...

    def redeliver(self, request: DesiredStateIoRequest) -> None: ...

    def close(self, timeout: float) -> bool: ...

    @property
    def command_costs(self) -> CallCostCounters: ...


class DesiredStateIoFactory(Protocol):
    def __call__(
        self,
        store: object,
        *,
        complete: Callable[[EffectCompleted[DesiredStateIoCompleted]], AdmissionResult],
        late_result: Callable[[str], object | None] | None = None,
        capacity: int = 128,
        retry_seconds: float = 0.01,
        actor_host: object = None,
    ) -> DesiredStateIoLane: ...


def _assert_immutable(value: object) -> None:
    if value is None or isinstance(value, str | bytes | bool | int | float | Enum):
        return
    if isinstance(value, tuple):
        for child in value:
            _assert_immutable(child)
        return
    if is_dataclass(value) and bool(
        getattr(type(value), "__dataclass_params__", None).frozen
    ):
        for field in fields(value):
            _assert_immutable(getattr(value, field.name))
        return
    raise TypeError(
        f"desired-state I/O requests require immutable values, got {type(value).__name__}"
    )
