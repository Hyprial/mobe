"""Fail-closed loader for the Rust transport binding contract."""

from __future__ import annotations

import importlib
from types import ModuleType


NATIVE_MODULE = "mobe._core.actors"
TRANSPORT_ABI_VERSION = 1
_REQUIRED_EXPORTS = (
    "TRANSPORT_ABI_VERSION",
    "ZENOH_VERSION",
    "Transport",
    "TransportClosed",
    "TransportTimeout",
    "TransportOverloaded",
    "TransportKeyRejected",
    "TransportConfigInvalid",
    "TransportNativeError",
)
_REQUIRED_METHODS = ("validate_endpoints", "drain_queries", "resume_queries")


class RustBindingUnavailable(RuntimeError):
    """The native Rust transport binding is missing or ABI-incompatible."""


def load_rust_transport() -> ModuleType:
    """Load and validate the Rust transport module without fallback."""
    try:
        actors = importlib.import_module("mobe._core.actors")
    except ImportError as error:
        raise RustBindingUnavailable(f"{NATIVE_MODULE} is not importable: {error}") from error
    module = getattr(actors, "transport", None)
    if module is None:
        raise RustBindingUnavailable(f"{NATIVE_MODULE}.transport is unavailable")
    missing = [name for name in _REQUIRED_EXPORTS if not hasattr(module, name)]
    if missing:
        raise RustBindingUnavailable(
            "transport ABI v1 exports are missing: " + ", ".join(missing)
        )
    version = getattr(module, "TRANSPORT_ABI_VERSION")
    if isinstance(version, bool) or not isinstance(version, int) or version != TRANSPORT_ABI_VERSION:
        raise RustBindingUnavailable(
            f"transport ABI version {version!r} does not match {TRANSPORT_ABI_VERSION}"
        )
    zenoh_version = getattr(module, "ZENOH_VERSION")
    if not isinstance(zenoh_version, str) or not zenoh_version.strip():
        raise RustBindingUnavailable("transport ZENOH_VERSION must be a non-empty string")
    missing = [name for name in _REQUIRED_METHODS if not hasattr(module.Transport, name)]
    if missing:
        raise RustBindingUnavailable(
            "the compiled Transport has no " + ", ".join(missing)
            + "; the native module is out of date and must be rebuilt"
        )
    return module
