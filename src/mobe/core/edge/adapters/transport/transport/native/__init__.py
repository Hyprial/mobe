"""Native transport adapters and implementation selection."""

from .adapter import RustTransport
from .loader import load_rust_transport
from .python_impl import PythonTransport
from .selection import (
    DEFAULT_IMPL,
    MOBE_TRANSPORT_IMPL,
    TransportImplementationError,
    TransportImplementationSelection,
    build_native_transport,
    select_transport_impl,
)

__all__ = [
    "DEFAULT_IMPL",
    "MOBE_TRANSPORT_IMPL",
    "PythonTransport",
    "RustTransport",
    "TransportImplementationError",
    "TransportImplementationSelection",
    "build_native_transport",
    "load_rust_transport",
    "select_transport_impl",
]
