"""Adapter intent record, re-exported for platform adapters and existing callers.

Decisions:
  The record and the legacy harness-to-adapter migration moved to
  ``mobe.core.runtime.ports`` so runtime reads it without importing the
  adapter edge (coordinator 2026-12-09, #511 architecture review).  This
  module keeps the names so edge and application callers resolve the same
  objects.
"""

from mobe.core.runtime.ports import (
    ADAPTER_PROVIDERS,
    DEFAULT_ADAPTER_PROVIDER,
    AdapterSpec,
    is_adapter_platform,
    is_adapter_provider,
    split_legacy_launch_rows,
)

__all__ = [
    "ADAPTER_PROVIDERS",
    "DEFAULT_ADAPTER_PROVIDER",
    "AdapterSpec",
    "is_adapter_platform",
    "is_adapter_provider",
    "split_legacy_launch_rows",
]
