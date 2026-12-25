"""Fixtures of the real-fault reconnect suite (#2271).

Decision record (file header; no inline comments by repository rule):
- Every session is built by ``build_native_transport`` and wrapped in
  ``TransportSessionAuthority`` exactly as the daemon opens it. The suite
  never names the retired Python adapter: the guard
  ``scripts/ci/check_no_python_zenoh.py`` has an exact ledger and this suite
  adds nothing to it. The product's default configuration is read from a
  session built without one, and a test overrides fields of that object.
- The implementation is a parameter, not the environment, and
  ``MOBE_TRANSPORT_IMPL`` is unset for every test. A missing Rust module
  fails the rust case in setup instead of skipping it.
- The sessions of a test use a short lease, two seconds, so that a cut
  outlasts the lease in seconds and not in half a minute. The daemon's own
  lease is not changed by this suite; the daemon test sets the environment
  variable the product reads.
- Two real loopback sessions per test on ports taken from probe sockets,
  connected only to each other: no scouting, no fixed sleeps.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from functools import cache

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.composition.actors import create_generation_scheduler
from mobe.core.edge.adapters.transport.transport.native.loader import RustBindingUnavailable
from mobe.core.edge.adapters.transport.transport.native.loader import load_rust_transport
from mobe.core.edge.adapters.transport.transport.native.selection import build_native_transport
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority
from mobe.core.runtime.ports import NativeTransport
from tests.support.runtime.native_transport import warm_native_transport_runtime

IMPLEMENTATIONS = ("python", "rust")
AUTHORITY_OPTIONS = {
    "actor_host_fallback": standalone_actor_host_registry,
    "scheduler_factory": create_generation_scheduler,
}
LEASE_MS = 2_000
CONNECT_RETRY_INITIAL_MS = 200
CONNECT_RETRY_MAX_MS = 400


def pytest_configure(config: pytest.Config) -> None:
    """Pay the native runtime's one-time descriptor costs before any test.

    tests/conftest.py does this when MOBE_TRANSPORT_IMPL is ``rust``. This
    suite selects the implementation by parameter, so it warms the runtime
    here instead; without it the first rust case is charged the runtime's
    process-wide descriptors.
    """

    warm_native_transport_runtime()


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "impl" in metafunc.fixturenames:
        metafunc.parametrize("impl", IMPLEMENTATIONS)


@pytest.fixture
def impl(request: pytest.FixtureRequest) -> str:
    """The implementation under test; the rust case needs the compiled binding."""

    value = request.param
    if value == "rust":
        try:
            load_rust_transport()
        except RustBindingUnavailable as error:
            pytest.fail(
                f"the rust case needs the compiled transport binding: {error}",
                pytrace=False,
            )
    return value


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


@cache
def default_config():
    """The product's default configuration, read from a session built without one."""

    with closing(build_native_transport(None, implementation="python")) as native:
        return native.config


def short_lease(**overrides):
    """The default configuration with the lease and the redial period of this suite."""

    values = {
        "lease_ms": LEASE_MS,
        "connect_retry_initial_ms": CONNECT_RETRY_INITIAL_MS,
        "connect_retry_max_ms": CONNECT_RETRY_MAX_MS,
    }
    values.update(overrides)
    return replace(default_config(), **values)


def open_session(impl: str, *, listen: tuple[str, ...] = (), connect: tuple[str, ...] = (), **overrides):
    """One real session of ``impl`` with a short lease, behind the authority.

    Asserts that the object behind the authority is the requested class: a
    session that silently came out as the other implementation must fail here,
    not in whichever test first notices a behaviour difference.
    """

    native = build_native_transport(
        replace(short_lease(), listen=listen, connect=connect),
        implementation=impl,
    )
    try:
        session = TransportSessionAuthority(native, **AUTHORITY_OPTIONS)
    except BaseException:
        native.close()
        raise
    expected = "RustTransport" if impl == "rust" else "PythonTransport"
    reported = session.transport_info()["impl"]
    if type(native).__name__ != expected or reported != impl:
        session.close()
        pytest.fail(
            f"a {impl} session was requested; built {type(native).__name__}, "
            f"transport_info reports {reported}"
        )
    return session


@pytest.fixture
def native(impl: str) -> Iterator[NativeTransport]:
    """The adapter of ``impl`` with no authority in front of it and a short lease."""

    adapter = build_native_transport(short_lease(), implementation=impl)
    expected = "RustTransport" if impl == "rust" else "PythonTransport"
    if type(adapter).__name__ != expected:
        adapter.close()
        pytest.fail(f"a {impl} adapter was requested; built {type(adapter).__name__}")
    try:
        yield adapter
    finally:
        adapter.close()
