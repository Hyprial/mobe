"""Public transport face: implementation selection and presence construction."""

from mobe.core.runtime.ports import PresenceDirectory

from ..native.selection import (
    TransportImplementationError,
    build_native_transport,
    select_transport_impl,
)
from ..presence import LivelinessDirectory


def build_presence_directory(session, **options) -> PresenceDirectory:
    return LivelinessDirectory(session, **options)


__all__ = [
    "TransportImplementationError",
    "build_native_transport",
    "build_presence_directory",
    "select_transport_impl",
]
