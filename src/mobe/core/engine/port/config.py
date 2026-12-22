# Decision record (file header; no inline comments by repository rule):
# - The port configuration is deliberately engine-neutral and small: policy
#   data, one engine-level event sink, the jitter source, and CPU accounting.
#   The pool retry cadence is per ActorPoolSpec. P6 extends create_engine(config)
#   for the native backend without changing this public shape.
# - A missing event_sink keeps the structural log sink the ABI adapter owns.
# - Backend selection is read from MOBE_ACTOR_BACKEND at each engine
#   construction, never cached. native is the only backend: an absent variable
#   or ``native`` selects it, and every other value, including the empty string
#   and the names of removed backends, is a configuration error. The native
#   loader reports a missing or foreign extension with
#   ActorBackendUnavailableError. Neither error falls back (#1676).
from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from mobe.core.engine.contracts import ActorEvent
from mobe.core.engine.policies import SupervisionPolicy
from mobe.kernel.impl.facts.cost_counters import (
    RuntimeCpuCounters,
    runtime_cpu_counters,
)

ACTOR_BACKEND_ENV = "MOBE_ACTOR_BACKEND"
NATIVE_BACKEND = "native"


class UnknownActorBackendError(ValueError):
    """MOBE_ACTOR_BACKEND names a backend that does not exist."""


class ActorBackendUnavailableError(RuntimeError):
    """The selected backend cannot be loaded; no other backend is substituted."""


def selected_actor_backend(
    environ: Mapping[str, str] | None = None,
) -> str:
    """Return ``native``; refuse any other configured value."""

    source = os.environ if environ is None else environ
    raw = source.get(ACTOR_BACKEND_ENV)
    if raw is None or raw == NATIVE_BACKEND:
        return NATIVE_BACKEND
    raise UnknownActorBackendError(
        f"{ACTOR_BACKEND_ENV}={raw!r} is not supported: native is the only actor "
        f"backend; unset {ACTOR_BACKEND_ENV}"
    )


@dataclass(frozen=True, slots=True)
class ActorEngineConfig:
    """Construction data for one actor engine port instance."""

    policies: Mapping[str, SupervisionPolicy] | None = None
    event_sink: Callable[[ActorEvent], None] | None = None
    random_source: Callable[[], float] | None = None
    cpu_accounting: RuntimeCpuCounters = runtime_cpu_counters
