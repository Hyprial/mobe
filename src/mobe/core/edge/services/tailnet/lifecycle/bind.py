# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - Holds the single deterministic bind(scope) implementation in edge;
#   runtime/ports/tailnet/ declares only Protocols and immutable values.
# - Pure validation over trusted committed metadata with zero sidecar I/O
#   and zero mapping tables.
# Decision record (tailnet-no-divergence A2, 2026-12-14):
# - Accepts only the neutral Scope(local_scope_id, tailnet_id, owns_network,
#   parent_scope_id) representation and fails closed on incomplete, self-
#   referential, or ownership-mismatched topology inputs.
"""Pure neutral scope-to-binding topology validation."""

from __future__ import annotations

from mobe.core.runtime.ports import Binding, Scope


def _require_trimmed(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError(f"{label} must be a non-empty trimmed string")
    return value


def bind(scope: Scope) -> Binding:
    """Resolve one neutral topological Scope to an immutable Binding."""
    if not isinstance(scope, Scope):
        raise TypeError(f"unsupported tailnet scope: {type(scope).__name__}")
    if not isinstance(scope.owns_network, bool):
        raise TypeError("owns_network must be a bool")
    local_scope_id = _require_trimmed(scope.local_scope_id, "local_scope_id")
    if scope.owns_network:
        if scope.parent_scope_id is not None:
            raise ValueError("owning scope must not specify parent_scope_id")
        if scope.tailnet_id is not None:
            tailnet_id = _require_trimmed(scope.tailnet_id, "tailnet_id")
            if tailnet_id != local_scope_id:
                raise ValueError("owning scope tailnet_id must match local_scope_id")
        else:
            tailnet_id = local_scope_id
        return Binding(
            local_scope_id=local_scope_id,
            network_owner_id=tailnet_id,
            tailnet_id=tailnet_id,
            owns_network=True,
        )
    tailnet_id = _require_trimmed(scope.tailnet_id, "tailnet_id")
    if tailnet_id == local_scope_id:
        raise ValueError("inherited scope tailnet_id must differ from local_scope_id")
    if scope.parent_scope_id is not None:
        parent_scope_id = _require_trimmed(scope.parent_scope_id, "parent_scope_id")
        if parent_scope_id == local_scope_id:
            raise ValueError(
                "inherited scope parent_scope_id must differ from local_scope_id"
            )
    return Binding(
        local_scope_id=local_scope_id,
        network_owner_id=tailnet_id,
        tailnet_id=tailnet_id,
        owns_network=False,
    )


__all__ = ["bind"]
