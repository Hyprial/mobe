"""Shared dual-transport session builders for transport parity and semantics tests.

Decision record (file header; no inline comments by repository rule):
- Every session is built via ``build_native_transport`` and wrapped in
  ``TransportSessionAuthority``, verifying the concrete native class name and
  ``transport_info()["impl"]`` so a misrouted selection fails in setup.
- ``default_transport_config`` reads the default configuration from a short-lived
  Python session without naming ``ZenohConfig``, keeping this module clean of
  legacy Python Zenoh imports.
- Missing Rust bindings fail setup loudly via ``pytest.fail`` instead of
  skipping the Rust arm.
"""

from __future__ import annotations

from contextlib import closing
from dataclasses import replace
from functools import cache
import socket
import time
from typing import Any

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.composition.actors import create_generation_scheduler
from mobe.core.edge.adapters.transport.transport.native.loader import (
    RustBindingUnavailable,
    load_rust_transport,
)
from mobe.core.edge.adapters.transport.transport.native.selection import (
    build_native_transport,
)
from mobe.core.edge.adapters.transport.transport.session_actor import (
    TransportSessionAuthority,
)
from mobe.core.runtime.ports import KeySpace

IMPLEMENTATIONS = ("python", "rust")

AUTHORITY_OPTIONS: dict[str, Any] = {
    "actor_host_fallback": standalone_actor_host_registry,
    "scheduler_factory": create_generation_scheduler,
}


def free_endpoint() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return f"tcp/127.0.0.1:{probe.getsockname()[1]}"


def require_transport_impl(value: str) -> str:
    if value == "rust":
        try:
            load_rust_transport()
        except RustBindingUnavailable as error:
            pytest.fail(
                f"the rust case needs the compiled transport binding: {error}",
                pytrace=False,
            )
    return value


@cache
def default_transport_config():
    with closing(build_native_transport(None, implementation="python")) as native:
        return native.config


def open_transport_session(
    impl: str,
    *,
    listen: tuple[str, ...] = (),
    connect: tuple[str, ...] = (),
    **authority_kwargs: Any,
) -> TransportSessionAuthority:
    require_transport_impl(impl)
    native = build_native_transport(
        replace(default_transport_config(), listen=listen, connect=connect),
        implementation=impl,
    )
    options = dict(AUTHORITY_OPTIONS)
    options.update(authority_kwargs)
    try:
        session = TransportSessionAuthority(native, **options)
    except BaseException:
        native.close()
        raise
    expected = "RustTransport" if impl == "rust" else "PythonTransport"
    try:
        reported = session.transport_info()["impl"]
    except BaseException:
        session.close()
        raise
    if type(native).__name__ != expected or reported != impl:
        session.close()
        pytest.fail(
            f"a {impl} session was requested; built {type(native).__name__}, "
            f"transport_info reports {reported}"
        )
    return session


def wait_pair_connected(
    owner: TransportSessionAuthority,
    observer: TransportSessionAuthority,
    *,
    timeout: float = 8.0,
) -> None:
    keys = KeySpace()
    probe_key = keys.actor_liveliness(f"probe.{time.time_ns():x}")
    token = owner.declare_liveliness(probe_key)
    try:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if any(
                sample.key == probe_key
                for sample in observer.get_liveliness(probe_key, timeout=0.2)
            ):
                return
            time.sleep(0.02)
        pytest.fail(
            f"connected loopback pair did not exchange liveliness probe within {timeout}s"
        )
    finally:
        token.close()
