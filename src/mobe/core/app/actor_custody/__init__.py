# Decision record (file header; no inline comments by repository rule):
# - P4 B3: a module outside the engine region must not construct the engine.
#   It takes cells, effect lanes and timers from an injected ActorHost.
# - Core boundary slice 1 (#1332, injection ruling 2026-12-20): ActorHostCustody
#   and its Protocols live in mobe.core.runtime.ports. This app-layer module
#   remains the composition root's single standalone ActorHostRegistry factory
#   (still exactly one ActorHostRegistry() construction site for
#   test_actor_host_ownership_gate) and re-exports ActorHostCustody for
#   app-layer and compatibility callers. No global registration hook is kept.
"""Composition-root actor-host custody fallback factory and compatibility re-export."""

from __future__ import annotations

from typing import TYPE_CHECKING

from mobe.core.runtime.ports import ActorHostCustody as ActorHostCustody

if TYPE_CHECKING:
    from mobe.core.app.composition.actors import ActorHostRegistry


def standalone_actor_host_registry() -> ActorHostRegistry:
    """Build one private ActorHostRegistry for standalone custody fallback."""

    from mobe.core.app.composition.actors import ActorHostRegistry

    return ActorHostRegistry()


__all__ = ["ActorHostCustody", "standalone_actor_host_registry"]
