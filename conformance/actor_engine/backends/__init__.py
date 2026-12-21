# Decision record (file header; no inline comments by repository rule):
# - This loader is the suite's adapter seam (spec 3.4, 15): it refuses any
#   ENGINE_ABI_VERSION other than 1 (LIFE-04) and fails closed when the native
#   module is absent (raise, never skip).
# - Native handler injection follows CL-2: the native module registers the
#   conformance factories through the Rust-side register_native_factory when it
#   is built with the test-only `conformance-handlers` feature.
# - conformance.env_panic_factory builds a trampoline, but panics at build()
#   while the environment variable MOBE_CONFORMANCE_BUILD_PANIC is "1". It
#   lets one case observe a native FACTORY panic at first start (SUP-10) and at
#   restart (SUP-06, E-9) without process-global build counters.
# - The Python trampoline serves the py-handler cases. The native module exports
#   no panic type, so its "panic" raises the suite-local
#   PanicException(BaseException), named like the one PyO3 raises.
# - The backend loads no mobe.kernel module (import-closure case).
"""Backend selection for the actor engine conformance suite."""

from __future__ import annotations

import importlib
from types import ModuleType

BACKENDS = ("native",)
NATIVE_MODULE = "mobe._core.actors"
TRAMPOLINE = "conformance.trampoline"
ENV_PANIC_FACTORY = "conformance.env_panic_factory"
BUILD_PANIC_ENV = "MOBE_CONFORMANCE_BUILD_PANIC"
REQUIRED_EXPORTS = (
    "ENGINE_ABI_VERSION",
    "Engine",
    "EffectCompleted",
    "NativeHandlerFactory",
    "ActorAdmissionError",
    "ActorFailedError",
    "ActorSpawnError",
)


class BackendLoadError(RuntimeError):
    """The selected backend cannot be used; the run must fail, not skip."""


def check_abi(module: ModuleType) -> ModuleType:
    """Refuse a module that does not expose exactly ABI v1 (LIFE-04)."""
    missing = [name for name in REQUIRED_EXPORTS if not hasattr(module, name)]
    if missing:
        raise BackendLoadError(f"{module.__name__} lacks ABI exports: {', '.join(missing)}")
    version = getattr(module, "ENGINE_ABI_VERSION")
    if type(version) is not int or version != 1:
        raise BackendLoadError(f"{module.__name__} reports ENGINE_ABI_VERSION={version!r}; adapter requires 1")
    return module


def load(name: str) -> ModuleType:
    if name not in BACKENDS:
        raise BackendLoadError(f"unknown backend {name!r}; choose one of {', '.join(BACKENDS)}")
    try:
        module = importlib.import_module(NATIVE_MODULE)
    except ImportError as exc:
        raise BackendLoadError(f"backend {name!r}: cannot import {NATIVE_MODULE} ({exc}); fail closed") from exc
    return check_abi(module)


def trampoline(command: object) -> object:
    """Shared handler body: ``"panic"`` panics, callables run, data echoes."""
    if isinstance(command, str) and command == "panic":
        raise PanicException("conformance panic")
    if callable(command):
        return command()
    return command


class PanicException(BaseException):
    """Suite-local panic raised by the Python trampoline."""
