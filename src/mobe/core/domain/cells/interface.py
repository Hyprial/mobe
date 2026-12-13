"""Identity-checked local Cell storage used in daemon composition and onboarding."""

from .persistence.cache_identity import CellRuntimeUnavailable, committed_user_storage, open_identity_cache

from .runtime.agents import (
    is_user_agent_cell, owned_harness_members, refuse_external_launch,
    refuse_foreign_owner_launch, require_agent_cell,
)

__all__ = [
    "CellRuntimeUnavailable", "committed_user_storage", "open_identity_cache",
    "is_user_agent_cell", "owned_harness_members", "require_agent_cell",
    "refuse_external_launch", "refuse_foreign_owner_launch",
]
