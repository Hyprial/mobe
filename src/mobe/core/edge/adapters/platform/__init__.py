"""External platform adapters.

Decision (credential-method retirement, 2026-12-09): the package is the
public face for the adapter-platform test that the request catalog needs; the
name loads lazily so importing one platform subpackage does not import the
spec. The lazy table follows the core-face ``_EXPORTS`` form so the boundary
gate can resolve the export.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mobe.core.edge.adapters.platform.spec import is_adapter_provider as is_adapter_provider

_EXPORTS = {
    'is_adapter_provider': ('mobe.core.edge.adapters.platform.spec', 'is_adapter_provider'),
}

__all__ = ["is_adapter_provider"]


def __getattr__(name: str):
    try:
        module, symbol = _EXPORTS[name]
    except KeyError:
        raise AttributeError(name) from None
    from importlib import import_module

    value = getattr(import_module(module), symbol)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
