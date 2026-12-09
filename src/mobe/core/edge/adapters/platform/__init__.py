"""External platform adapters.

Decision (provider retirement, 2026-12-09): the package is the public face for
the adapter-provider test that the request catalog needs; the name loads
lazily so importing one platform subpackage does not import the spec.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .spec import is_adapter_provider

__all__ = ["is_adapter_provider"]


def __getattr__(name: str) -> Any:
    if name == "is_adapter_provider":
        from .spec import is_adapter_provider

        return is_adapter_provider
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
