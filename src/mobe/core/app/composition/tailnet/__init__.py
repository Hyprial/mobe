"""App-layer composition for the unified per-home tailnet service."""

from .startup import (
    OwedDiscovery,
    build_tailnet_service,
    prepare_startup_spaces,
    replay_owed_receipts,
    retry_owed_discovery,
    start_before_transport,
)

__all__ = [
    "OwedDiscovery",
    "build_tailnet_service",
    "prepare_startup_spaces",
    "replay_owed_receipts",
    "retry_owed_discovery",
    "start_before_transport",
]
