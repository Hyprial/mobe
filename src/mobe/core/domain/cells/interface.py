"""Identity-checked local Cell storage used in daemon composition and onboarding.

The S8 launch refusals for external-custody and foreign-owner agents are also
exported here (2026-12-09): ``agent.start`` runs them before its model-binding
admission, as ``lifecycle.start`` does.
"""

from .persistence.cache_identity import (
    CellRuntimeUnavailable,
    committed_user_storage,
    open_identity_cache,
)

from .runtime.agents import (
    is_user_agent_cell,
    owned_harness_members,
    refuse_external_launch,
    refuse_foreign_owner_launch,
    require_agent_cell,
)

__all__ = [
    "CellRuntimeUnavailable",
    "committed_user_storage",
    "open_identity_cache",
    "is_user_agent_cell",
    "owned_harness_members",
    "refuse_external_launch",
    "refuse_foreign_owner_launch",
    "require_agent_cell",
]
