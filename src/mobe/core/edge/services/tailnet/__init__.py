# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - Public face of the unified daemon tailnet module under
#   core/edge/services/tailnet/ (registered in DECLARED_CORE_FACES).
# - Root contains only this public entry plus private implementation packages
#   (lifecycle/, sidecar/, receipts/).
"""Unified daemon tailnet lifecycle module public face."""

from .lifecycle import (
    TailnetService,
    active_members,
    bind,
    candidates,
    owner_for_key,
    public_observation,
    seed_members,
)
from .receipts import (
    EXPIRED_REDEMPTION_TEXT,
    clear_degraded_redemption,
    degraded_redemption_path,
    hold_stale_redemptions,
    initialize_once,
    parse_legacy_member,
    read_degraded_redemption,
    read_receipts,
    receipt_path,
    record_degraded_redemption,
    redemption_retry_delay_ms,
    stale_redemption_code,
    startup_exclusions,
    validate_managed_listeners,
)
from .sidecar import (
    DeviceKeyReader,
)

__all__ = [
    "DeviceKeyReader",
    "EXPIRED_REDEMPTION_TEXT",
    "TailnetService",
    "active_members",
    "bind",
    "candidates",
    "clear_degraded_redemption",
    "degraded_redemption_path",
    "hold_stale_redemptions",
    "initialize_once",
    "owner_for_key",
    "parse_legacy_member",
    "public_observation",
    "read_degraded_redemption",
    "read_receipts",
    "receipt_path",
    "record_degraded_redemption",
    "redemption_retry_delay_ms",
    "seed_members",
    "stale_redemption_code",
    "startup_exclusions",
    "validate_managed_listeners",
]
