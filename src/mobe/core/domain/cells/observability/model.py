"""Immutable cell attachment diagnostics, never agent or process authority."""

from dataclasses import dataclass
from typing import Literal

from mobe.core.runtime.ports.interface import (
    BaseRunState as BaseRunState,
    ObservationHealth as ObservationHealth,
    RunCertainty as RunCertainty,
    RunFacts as RunFacts,
    RunScope as RunScope,
    RunState as RunState,
)
from mobe.kernel import LifecycleSnapshot, LifecycleTarget


@dataclass(frozen=True, slots=True)
class CellSnapshot:
    actor: str
    diagnostic_incarnation: str
    binding_revision: int | None
    target: LifecycleTarget
    custody: Literal["managed", "external", "none"]
    lifecycle: LifecycleSnapshot
