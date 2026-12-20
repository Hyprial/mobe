# Decision notes (D4 slice 5, 2026-12-08):
# - Runs after each service-connect reconcile, on the manager's own scheduler,
#   so the mapping it reads is the one that reconcile just settled and daemon
#   shutdown drains it with the manager.
# - The grant consumer says which model-gateway grants exist and which may only
#   be unreadable; the manager says where each one listens; the gateway adapter
#   owns everything about the local Magpie objects and its ownership ledger.
# - One log line per change of state or redacted diagnosis, not per pass.
"""Keep the local model gateways in step with the model-gateway grants."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol


STATE_EVENT = "service.grant.gateway.state"
_WARN = frozenset({"conflict", "unavailable", "withdrawing"})


_Key = tuple[str, str, str]
_STEPS = frozenset({"ledger-read", "ledger-write", "management", "save", "save-readback", "delete", "delete-readback"})
_REASONS = frozenset({
    "ledger_unreadable", "ledger_unwritable", "management_unavailable", "authorization_rejected",
    "gateway_address", "gateway_discovery", "gateway_identity", "gateway_offline", "gateway_response", "gateway_timeout",
    "private_state_invalid", "private_state_unavailable", "request_refused", "target_not_found",
    "service_unavailable", "service_missing", "service_manager_unavailable", "outcome_unknown", "conflict",
})


def _diagnostic(step: str, reason: str) -> dict[str, str]:
    return {
        "step": step if type(step) is str and step in _STEPS else "unknown",
        "reason": reason if type(reason) is str and reason in _REASONS else "unknown",
    }


class GatewaySource(Protocol):
    def gateway_view(self) -> Any: ...


class Gateways(Protocol):
    def reconcile(
        self, wanted: dict[Any, dict | str], held: Callable[[Any], bool],
        *, diagnostics: dict[_Key, tuple[str, str]],
    ) -> dict[_Key, str]: ...


class GatewayPass:
    """One pass: wanted grants with their mappings in, gateway states out."""

    def __init__(self, source: GatewaySource, gateways: Gateways, log: Callable[..., None]) -> None:
        self._source = source
        self._gateways = gateways
        self._log = log
        self._states: dict[_Key, tuple[str, dict[str, str]]] = {}

    def __call__(self, mapping_of: Callable[[Any], dict | str]) -> None:
        view = self._source.gateway_view()
        if view is None:
            return
        diagnostics: dict[_Key, tuple[str, str]] = {}
        states = self._gateways.reconcile(
            {origin: mapping_of(origin) for origin in view.origins}, view.held, diagnostics=diagnostics
        )
        observed = {}
        for key, state in sorted(states.items()):
            details = _diagnostic(*diagnostics[key]) if state in _WARN and key in diagnostics else {}
            observed[key] = state, details
            if self._states.get(key) != observed[key]:
                org, grantor, grant_id = key
                level = "warn" if state in _WARN else "info"
                self._log(level, "service", STATE_EVENT, org=org, grantor=grantor, grantId=grant_id, state=state, **details)
        self._states = observed


__all__ = ["STATE_EVENT", "GatewayPass"]
