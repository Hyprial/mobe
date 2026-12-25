"""Explicit transport implementation selection and fail-closed construction."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

from .adapter import RustTransport
from .loader import RustBindingUnavailable, load_rust_transport
from .python_impl import PythonTransport


MOBE_TRANSPORT_IMPL = "MOBE_TRANSPORT_IMPL"
DEFAULT_IMPL = "python"


@dataclass(frozen=True, slots=True)
class TransportImplementationSelection:
    implementation: str
    source: str


class TransportImplementationError(RuntimeError):
    def __init__(self, event: str, fields: dict[str, str]):
        self.event = event
        self.fields = fields
        super().__init__(f"{event}: {fields}")


def select_transport_impl(
    environ: Mapping[str, str] | None = None,
) -> TransportImplementationSelection:
    values = os.environ if environ is None else environ
    raw = values.get(MOBE_TRANSPORT_IMPL)
    if raw is None:
        return TransportImplementationSelection(DEFAULT_IMPL, "default")
    if raw not in {"python", "rust"}:
        raise TransportImplementationError(
            "zenoh.transport.impl_invalid", {"implementation": raw}
        )
    return TransportImplementationSelection(raw, "env")


def build_native_transport(
    config,
    *,
    implementation: str | None = None,
    selection: TransportImplementationSelection | None = None,
    event_sink=None,
    actor_host=None,
    rust_module=None,
):
    if selection is None and implementation is None:
        raise TypeError("build_native_transport needs a selection or implementation from its caller")
    selected = selection or TransportImplementationSelection(implementation, "env")
    if selected.implementation == "python":
        native = PythonTransport(
            config, event_sink=event_sink, actor_host=actor_host
        )
    else:
        try:
            module = load_rust_transport() if rust_module is None else rust_module
        except RustBindingUnavailable as error:
            raise TransportImplementationError(
                "zenoh.transport.impl_unavailable",
                {"implementation": "rust", "reason": str(error)},
            ) from error
        native = RustTransport(
            config,
            event_sink=event_sink,
            actor_host=actor_host,
            module=module,
        )
    native.implementation = selected.implementation
    native.implementation_source = selected.source
    return native
