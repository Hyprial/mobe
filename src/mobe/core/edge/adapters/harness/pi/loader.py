"""Interactive Pi binding root and environment selection retained for P67-B (#2827).

Only the two existing interactive selection definitions (``pi_sdk_launch_from_spec`` and
``pi_sdk_launch_from_runtime_context``) remain here to serve pinned logical model bindings
without reviving the removed Node loader, SDK, or RPC paths. This module retires together
with ``pi/interface/gateway.py`` once bound Pi launches move off isolated native roots.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mobe.core.runtime.ports.interface import AgentRuntimeContext
    from mobe.kernel import HarnessLaunchSpec

__all__ = [
    'PiInteractiveSelection',
    'pi_sdk_launch_from_runtime_context',
    'pi_sdk_launch_from_spec',
]


@dataclass(frozen=True, slots=True)
class PiInteractiveSelection:
    """Resolved native root, session root, environment, and model choice for one Pi start."""

    native_root: Path
    session_root: Path
    environment: dict[str, str]
    vendor: str | None
    model: str | None


def pi_sdk_launch_from_spec(
    spec: HarnessLaunchSpec,
    *,
    context: AgentRuntimeContext,
    vendor: str | None = None,
    model: str | None = None,
    gateway_launch=None,
) -> PiInteractiveSelection:
    """Select the interactive Pi native/session roots for either a pinned binding or native start."""
    if gateway_launch is None and spec.model_binding is not None:
        raise ValueError('Pi logical binding requires model execution')
    roots = None
    if gateway_launch is not None:
        from .interface.gateway import gateway_roots

        if vendor is not None or model != spec.model:
            raise ValueError('Pi model options conflict with the logical binding')
        roots = gateway_roots(spec, gateway_launch)
        vendor = 'magpie'
    return pi_sdk_launch_from_runtime_context(
        context,
        gateway_roots=roots,
        vendor=vendor,
        model=model,
    )


def pi_sdk_launch_from_runtime_context(
    context: AgentRuntimeContext,
    *,
    gateway_roots: tuple[Path, Path] | None = None,
    vendor: str | None = None,
    model: str | None = None,
) -> PiInteractiveSelection:
    """Use the admitted native state or the member's isolated gateway state."""
    native, sessions = gateway_roots or (context.roots.native_root, context.roots.session_root)
    environment = context.environment()
    if gateway_roots is not None:
        environment = {**environment, 'PI_CODING_AGENT_DIR': str(native)}
    return PiInteractiveSelection(native, sessions, environment, vendor, model)
