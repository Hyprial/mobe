"""Lifecycle kinds/states/specs/operations and the domain port protocol."""

from __future__ import annotations

from __future__ import annotations
from __future__ import annotations
from dataclasses import dataclass
from enum import StrEnum
from typing import Callable, Literal
from mobe.kernel import HarnessLaunchSpec, PortAdmission
from mobe.core.runtime.harness.runtime.ports  import (
    HarnessLaunchProjection,
)
from mobe.core.runtime.ports import (
    AgentLifecycleMutationPort,
    AtomicLifecycleMutationPort,
    HarnessLifecycleMutationPort,
    LifecycleKind as LifecycleKind,
    LifecycleOperation as LifecycleOperation,
    RouteLifecycleMutationPort,
)
from mobe.kernel import LifecycleMutationRequest
from mobe.core.edge.adapters.transport.network.route_ports  import (
    RouteSpec,
)


class LifecycleState(StrEnum):
    RUNNING = "running"
    COMPENSATING = "compensating"
    COMPLETED = "completed"
    COMPENSATED = "compensated"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class LifecycleSpec:
    agent_name: str
    actor: str
    harness: HarnessLaunchProjection
    route: RouteSpec
    interruption_reason: str | None = None
    expected_entity_token: str | None = None
    keep_intent: bool = False
    retained_stopped: HarnessLaunchSpec | None = None
    deactivate_fences: tuple[tuple[str, str | None], ...] = ()
    expected_launch_attempt: str | None = None
    retire_observed_harness: bool = False
    defer_handover: bool = False

    def connector_stop(self) -> HarnessLaunchSpec:
        """A first launch has no prior session. Use the journaled launch as its stop candidate."""
        return self.retained_stopped or HarnessLaunchSpec.from_json(
            {**self.harness.to_payload(), "status": "stopped"}, "lifecycle.connector"
        )

    def __post_init__(self) -> None:
        if self.expected_entity_token is not None and (
            not isinstance(self.expected_entity_token, str)
            or not self.expected_entity_token.strip()
        ):
            raise ValueError("expected_entity_token must not be blank")


@dataclass(frozen=True, slots=True)
class LifecycleResult:
    operation_id: str
    state: LifecycleState
    completed_effects: tuple[str, ...]
    compensated_effects: tuple[str, ...]
    error: str | None = None
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class LifecyclePorts:
    agent: AgentLifecycleMutationPort
    harness: HarnessLifecycleMutationPort
    route: RouteLifecycleMutationPort
    confirm_terminal_end: Callable[[LifecycleMutationRequest], bool] | None = None


class LifecycleDomainPort:
    """Composition adapter for a receipt-producing typed domain port.

    The wrapped domain, not this adapter, must commit
    :class:`LifecycleMutationCompleted` provenance in the same transaction as
    its mutation.  This class intentionally has no projection/pre-read hook.
    """

    def __init__(
        self,
        domain: Literal["agent", "harness"],
        commands: AtomicLifecycleMutationPort,
        *,
        generation: Callable[[], int],
        version: Callable[[], int],
        retire_receipt: Callable[[str, str], bool],
        confirm_receipt_retired: Callable[[str, str], None],
    ) -> None:
        self.domain = domain
        self._commands = commands
        self._generation = generation
        self._version = version
        self._retire_receipt = retire_receipt
        self._confirm_receipt_retired = confirm_receipt_retired

    @property
    def generation(self) -> int:
        return self._generation()

    @property
    def version(self) -> int:
        return self._version()

    def retire_receipt(self, attempt_token: str, resource_token: str) -> bool:
        return self._retire_receipt(attempt_token, resource_token)

    def confirm_receipt_retired(self, attempt_token: str, resource_token: str) -> None:
        self._confirm_receipt_retired(attempt_token, resource_token)

    def submit(self, command: LifecycleMutationRequest) -> PortAdmission:
        return self._commands.submit(command)


@dataclass(frozen=True, slots=True)
class _Step:
    name: str
    domain: str
    spec: LifecycleSpec
    forward: str
    inverse: str
    route_owner: str | None = None
    cleanup_reason: str | None = None


class LifecycleOperationConflict(RuntimeError):
    pass


class LifecycleStepFailed(RuntimeError):
    def __init__(self, detail: str, *, code: str | None = None) -> None:
        super().__init__(detail)
        self.code = code


class LifecycleStepUnresolved(RuntimeError):
    """An admitted effect may have run but has no committed completion yet."""
