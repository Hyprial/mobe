"""Public engine face for teleport operations consumed outside the engine.

Decisions recorded here instead of inline:

* Teleport wiring imports daemon composition lazily at call time, so its
  exports live on ``mobe.core.engine.interface`` rather than ``mobe.core.engine``
  to keep the package root and ``agent_sdk`` launch policy import chains free of
  teleport wiring and platform adapters.
"""

from __future__ import annotations

from .teleport.errors import (
    TELEPORT_ERROR_CODES,
    TELEPORT_REBUILDING_CODE,
    TELEPORT_REBUILDING_MESSAGE,
    TeleportError,
)
from .teleport.source.errors import TeleportRunError
from .transfer.archive.bundle import export_bundle


def source_service(*args, **kwargs):
    from .teleport.wiring.source import source_service as _source_service

    return _source_service(*args, **kwargs)


__all__ = [
    "TELEPORT_ERROR_CODES",
    "TELEPORT_REBUILDING_CODE",
    "TELEPORT_REBUILDING_MESSAGE",
    "TeleportError",
    "TeleportRunError",
    "export_bundle",
    "source_service",
]
