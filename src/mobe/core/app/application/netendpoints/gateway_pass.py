# Decision notes (D4 slice 5, 2026-12-08):
# - Runs after each service-connect reconcile, on the manager's own scheduler,
#   so the mapping it reads is the one that reconcile just settled and daemon
#   shutdown drains it with the manager.
# - The grant consumer says which model-gateway grants exist and which may only
#   be unreadable; the manager says where each one listens; the gateway adapter
#   owns everything about the local Magpie objects and its ownership ledger.
# - One log line per change of state, not per pass.
"""Keep the local model gateways in step with the model-gateway grants."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol


STATE_EVENT = "service.grant.gateway.state"
_WARN = frozenset({"conflict", "unavailable", "withdrawing"})


class GatewaySource(Protocol):
    def gateway_view(self) -> Any: ...


class Gateways(Protocol):
    def reconcile(
        self, wanted: dict[Any, dict | str], held: Callable[[Any], bool]
    ) -> dict[tuple[str, str, str], str]: ...


class GatewayPass:
    """One pass: wanted grants with their mappings in, gateway states out."""

    def __init__(self, source: GatewaySource, gateways: Gateways, log: Callable[..., None]) -> None:
        self._source = source
        self._gateways = gateways
        self._log = log
        self._states: dict[tuple[str, str, str], str] = {}

    def __call__(self, mapping_of: Callable[[Any], dict | str]) -> None:
        view = self._source.gateway_view()
        if view is None:
            return
        states = self._gateways.reconcile({origin: mapping_of(origin) for origin in view.origins}, view.held)
        for key, state in sorted(states.items()):
            if self._states.get(key) != state:
                org, grantor, grant_id = key
                level = "warn" if state in _WARN else "info"
                self._log(level, "service", STATE_EVENT, org=org, grantor=grantor, grantId=grant_id, state=state)
        self._states = states


__all__ = ["STATE_EVENT", "GatewayPass"]
