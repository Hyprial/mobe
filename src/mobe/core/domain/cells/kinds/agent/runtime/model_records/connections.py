"""Versioned local model connections share the Secret record and its write lock.

Pure connection value object and validators are re-exported from
mobe.core.runtime.ports.interface for existing domain callers.
"""

from __future__ import annotations

from mobe.core.runtime.ports.interface import (
    PROFILE as PROFILE,
    ModelConnection as ModelConnection,
    configuration as configuration,
    integer as integer,
    validate_endpoint as validate_endpoint,
    validate_key as validate_key,
)

__all__ = [
    "PROFILE",
    "ModelConnection",
    "configuration",
    "integer",
    "validate_endpoint",
    "validate_key",
]
