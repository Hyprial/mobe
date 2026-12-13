"""Delivery intercept wiring (unified-hooks H3)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping

from mobe.core.app.hooks import (
    DeliveryHookService,
    harness_supports_delivery_intercept,
)
from mobe.kernel import HookInterceptPort, parse_agent_uri

if TYPE_CHECKING:
    from mobe.core.app.hooks import DaemonHookService


def wire_delivery_hooks(
    *,
    daemon_hooks: "DaemonHookService",
    hook_invoker: Any,
    hook_consumers: Mapping[str, object] | None,
    node_id: str,
    desired_state: Any,
    logger: Any,
) -> DeliveryHookService:
    """Compose the delivery intercept service over the daemon hook bus."""

    del hook_consumers

    def delivery_intercept_supported(actor: str) -> bool:
        parsed = parse_agent_uri(actor)
        if parsed is None or parsed[1] != node_id:
            return True
        from mobe.core.runtime.harness.capabilities import worker_spec

        spec = worker_spec(desired_state.load().harnesses, parsed[2])
        if spec is None:
            return True
        return harness_supports_delivery_intercept(spec.harness)

    return DeliveryHookService(
        hooks=daemon_hooks,
        port=HookInterceptPort(invoke=hook_invoker.invoke, logger=logger),
        supports_injection=delivery_intercept_supported,
        logger=logger,
    )


def wire_session_writes(app, *, daemon_hooks: "DaemonHookService", inbox: Any) -> None:
    from mobe.core.app.application.messaging.session_writes import conversation_port
    from mobe.core.app.session_plugins import wire_app_session_plugins

    wire_app_session_plugins(
        app, daemon_hooks=daemon_hooks, inbox=inbox, plugins=None,
        conversation_port=app._session_conversation_port or conversation_port(app),
        recap_generator=app._recap_generator,
    )


__all__ = ["wire_delivery_hooks", "wire_session_writes"]
