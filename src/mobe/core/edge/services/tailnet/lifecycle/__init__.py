"""Lifecycle operations and read-only projections for the unified tailnet service."""

from .bind import bind
from .create import create_tailnet, seed_members
from .departure import RemovalJournal
from .invite import invite_tailnet
from .join import join_tailnet, retry_degraded_redemption
from .projection import (
    DAMAGED_TEXT,
    active_members,
    candidates,
    list_events,
    newly_damaged,
    owner_for_key,
    public_observation,
    readiness_from_observation,
    snapshot_from_raw,
)
from .service import TailnetService

__all__ = [
    "DAMAGED_TEXT",
    "RemovalJournal",
    "TailnetService",
    "active_members",
    "bind",
    "candidates",
    "create_tailnet",
    "invite_tailnet",
    "join_tailnet",
    "list_events",
    "newly_damaged",
    "owner_for_key",
    "public_observation",
    "readiness_from_observation",
    "retry_degraded_redemption",
    "seed_members",
    "snapshot_from_raw",
]
