# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - Holds the single deterministic bind(scope) implementation in edge;
#   runtime/ports/tailnet/ declares only Protocols and immutable values.
# - Pure validation over trusted committed metadata with zero sidecar I/O
#   and zero mapping tables.
"""Pure scope-to-binding resolution for root, sub/grandchild, and personal scopes."""

from __future__ import annotations

from mobe.core.runtime.ports import Binding, RootSpace, Scope, SubSpace, UserCell
from mobe.kernel import subject_cell_id


def _require_trimmed(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError(f"{label} must be a non-empty trimmed string")
    return value


def bind(scope: Scope) -> Binding:
    """Resolve committed root, sub/grandchild, or personal scope to a Binding."""
    if isinstance(scope, RootSpace):
        space_id = _require_trimmed(scope.space_id, "space_id")
        return Binding(
            kind="root",
            local_scope_id=space_id,
            network_owner_id=space_id,
            tailnet_id=space_id,
            owns_network=True,
        )
    if isinstance(scope, SubSpace):
        space_id = _require_trimmed(scope.space_id, "space_id")
        root_space_id = _require_trimmed(scope.root_space_id, "root_space_id")
        if root_space_id == space_id:
            raise ValueError(
                "sub-space root_space_id must differ from its local space_id"
            )
        if scope.parent_space_id is not None:
            parent_space_id = _require_trimmed(scope.parent_space_id, "parent_space_id")
            if parent_space_id == space_id:
                raise ValueError(
                    "sub-space parent_space_id must differ from its local space_id"
                )
        return Binding(
            kind="sub",
            local_scope_id=space_id,
            network_owner_id=root_space_id,
            tailnet_id=root_space_id,
            owns_network=False,
        )
    if isinstance(scope, UserCell):
        raw = _require_trimmed(scope.uid, "uid")
        if raw.startswith("user:"):
            raw = raw.removeprefix("user:")
        if (
            not raw
            or raw.strip() != raw
            or ":" in raw
            or any(ch.isspace() for ch in raw)
        ):
            raise ValueError("user cell uid must be a valid non-empty subject")
        subject = raw if raw.startswith("u.") else f"u.{raw}"
        if subject == "u.":
            raise ValueError("user cell uid must contain a subject after 'u.'")
        cell_id = subject_cell_id("user", subject)
        if scope.cell_id is not None:
            provided = _require_trimmed(scope.cell_id, "cell_id")
            if provided != cell_id:
                raise ValueError(
                    "user cell_id does not match uid-derived subject cellId"
                )
        return Binding(
            kind="personal",
            local_scope_id=cell_id,
            network_owner_id=cell_id,
            tailnet_id=cell_id,
            owns_network=True,
        )
    raise TypeError(f"unsupported tailnet scope: {type(scope).__name__}")


__all__ = ["bind"]
