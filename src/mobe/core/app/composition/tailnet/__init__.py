"""App-layer composition for the unified per-home tailnet service."""

from .startup import (
    build_tailnet_service,
    prepare_startup_spaces,
    replay_owed_receipts,
    start_before_transport,
)

__all__ = [
    "build_tailnet_service",
    "prepare_startup_spaces",
    "replay_owed_receipts",
    "start_before_transport",
]
