# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - Public face of the unified daemon tailnet module under
#   core/edge/services/tailnet/ (registered in DECLARED_CORE_FACES).
# - Root contains only this public entry plus private implementation packages
#   (lifecycle/, sidecar/, receipts/).
# Decision record (tailnet-module-unification slice 4, 2026-12-13):
# - Exposes consolidated offline maintenance, settings, left-orgs, and
#   migration hardening helpers (OfflineMembership, TailnetRepinEngine,
#   tailnet_settings, pin_authority, private_inbound, durable_json_write,
#   read_left_orgs, offline_rows, space_skip_reason, select_authority,
#   dedupe_rows, validate_row) on the declared tailnet public face without
#   exposing repin on online TailnetPort.
# Decision record (tailnet-module-unification slice 5, 2026-12-13):
# - Exposes per-tailnet credential workflow and runtime symbols relocated from
#   core/domain/cells/kinds/user/device/tailnet/ to credentials/ so mobe.identity
#   and identity_facade/types consume the declared tailnet public face.
"""Unified daemon tailnet lifecycle module public face."""

from .credentials import (
    TailnetAuthorityBinding,
    TailnetAuthorityPin,
    TailnetCredentialAssociation,
    TailnetCredentialContext,
    TailnetCredentialError,
    TailnetCredentialOperation,
    TailnetCredentialWorkflow,
    TailnetCredentials,
    TailnetMember,
    TailnetMembership,
)
from .lifecycle import (
    DAMAGED_TEXT,
    RemovalJournal,
    TailnetService,
    active_members,
    bind,
    candidates,
    list_events,
    newly_damaged,
    owner_for_key,
    public_observation,
    seed_members,
)
from .maintenance import (
    LEFT_ORGS_RELPATH,
    OfflineMembership,
    TailnetRepinEngine,
    dedupe_rows,
    durable_json_write,
    left_orgs_path,
    offline_rows,
    pin_authority,
    private_inbound,
    read_left_orgs,
    select_authority,
    space_skip_reason,
    stored_removals,
    tailnet_settings,
    validate_row,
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
    DeviceKeys,
    daemon_forwarding_environment,
)

__all__ = [
    "DAMAGED_TEXT",
    "DeviceKeyReader",
    "DeviceKeys",
    "EXPIRED_REDEMPTION_TEXT",
    "LEFT_ORGS_RELPATH",
    "OfflineMembership",
    "TailnetAuthorityBinding",
    "TailnetAuthorityPin",
    "TailnetCredentialAssociation",
    "TailnetCredentialContext",
    "TailnetCredentialError",
    "TailnetCredentialOperation",
    "TailnetCredentialWorkflow",
    "TailnetCredentials",
    "TailnetMember",
    "TailnetMembership",
    "TailnetRepinEngine",
    "RemovalJournal",
    "TailnetService",
    "active_members",
    "bind",
    "candidates",
    "clear_degraded_redemption",
    "daemon_forwarding_environment",
    "dedupe_rows",
    "degraded_redemption_path",
    "durable_json_write",
    "hold_stale_redemptions",
    "initialize_once",
    "left_orgs_path",
    "offline_rows",
    "list_events",
    "newly_damaged",
    "owner_for_key",
    "parse_legacy_member",
    "pin_authority",
    "private_inbound",
    "public_observation",
    "read_degraded_redemption",
    "read_left_orgs",
    "read_receipts",
    "receipt_path",
    "record_degraded_redemption",
    "redemption_retry_delay_ms",
    "seed_members",
    "select_authority",
    "space_skip_reason",
    "stale_redemption_code",
    "startup_exclusions",
    "stored_removals",
    "tailnet_settings",
    "validate_managed_listeners",
    "validate_row",
]
