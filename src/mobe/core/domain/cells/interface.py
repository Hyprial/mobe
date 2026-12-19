"""Identity-checked local Cell storage used in daemon composition and onboarding."""

from .actor.contracts import CellDispatchEnvelope
from .persistence.cache_identity import CellRuntimeUnavailable, committed_user_storage, open_identity_cache
from .runtime.agents import (
    is_user_agent_cell, owned_harness_members, refuse_external_launch,
    refuse_foreign_owner_launch, require_agent_cell,
)
from .user_agent.local_target import canonical_user_end
from .user_agent.naming import (
    USER_AGENT_TEMPLATE,
    is_user_agent_address,
    refuse_user_agent_work,
)

__all__ = [
    "CellDispatchEnvelope",
    "CellRuntimeUnavailable", "committed_user_storage", "open_identity_cache",
    "USER_AGENT_TEMPLATE",
    "canonical_user_end",
    "is_user_agent_address",
    "is_user_agent_cell", "owned_harness_members", "require_agent_cell",
    "refuse_external_launch", "refuse_foreign_owner_launch",
    "refuse_user_agent_work",
]
