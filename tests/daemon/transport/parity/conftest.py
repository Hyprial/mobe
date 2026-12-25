"""Fixtures of the transport parity suite.

Decision record (file header; no inline comments by repository rule):
- Every session is built by ``build_native_transport`` and wrapped in
  ``TransportSessionAuthority`` exactly as the daemon does in
  ``core/app/application/netendpoints/endpoints.py::_open_transport``. The
  suite never builds ``ZenohTransport`` or the Rust binding directly: that is
  the gap that let the Rust transport ship with no test reaching it.
- The implementation is a parameter, not the environment. ``MOBE_TRANSPORT_IMPL``
  is unset for every test, so ``impl`` alone chooses the transport and nothing
  in the daemon path can select another implementation behind its back.
- A missing Rust module fails the rust case in setup instead of skipping it. A
  skip would remove the rust half of the suite and still report a green run.
- Two real loopback sessions per test on ports taken from probe sockets,
  connected only to each other: no scouting, no fixed sleeps.
- ``_native`` is read once per session, on purpose: the class of the object
  behind the authority is the fact under test (see the parity report, Part A),
  and no public name states it. The class is compared by name so this
  module does not import the adapter package at load time.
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

from .support import IMPLEMENTATIONS, free_endpoint

AUTHORITY_OPTIONS = {
    "actor_host_fallback": standalone_actor_host_registry,
    "scheduler_factory": create_generation_scheduler,
}


def pytest_configure(config: pytest.Config) -> None:
    """Pay the native runtime's one-time descriptor costs before any test.

    tests/conftest.py does this when MOBE_TRANSPORT_IMPL is ``rust``. This
    suite selects the implementation by parameter, so it warms the runtime
    here instead; without it the first rust case is charged the runtime's
    process-wide descriptors and fails the leak guard of card #77.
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
def _default_config():
    """The product's default configuration, read from a session built without one.

    Naming the configuration class here would be a new Python use of the
    retired adapter, which scripts/ci/check_no_python_zenoh.py refuses.
    """

    with closing(build_native_transport(None, implementation="python")) as native:
        return native.config


def open_session(
    impl: str,
    *,
    listen: tuple[str, ...] = (),
    connect: tuple[str, ...] = (),
) -> TransportSessionAuthority:
    """One real session of ``impl`` behind the authority, as the daemon opens it.

    Asserts that the object behind the authority is the requested class: a
    session that silently came out as the other implementation must fail here,
    not in whichever test first notices a behaviour difference.
    """

    native = build_native_transport(
        replace(_default_config(), listen=listen, connect=connect),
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


class Linked:
    """Two connected sessions and the endpoint that connects them.

    ``endpoint`` is what the dialing session connects to. A test that rebuilds
    the dialing session passes it again, which is what the daemon does when it
    reconnects: the session is torn down and re-established with the same peer.
    """

    def __init__(self, impl: str) -> None:
        self.endpoint = free_endpoint()
        self.owner = open_session(impl, listen=(self.endpoint,))
        try:
            self.peer = open_session(impl, connect=(self.endpoint,))
        except BaseException:
            self.owner.close()
            raise

    def close(self) -> None:
        self.peer.close()
        self.owner.close()


def _linked(impl: str) -> Iterator[Linked]:
    linked = Linked(impl)
    try:
        yield linked
    finally:
        linked.close()


@pytest.fixture
def linked(impl: str) -> Iterator[Linked]:
    yield from _linked(impl)


@pytest.fixture
def pair(impl: str) -> Iterator[tuple[TransportSessionAuthority, TransportSessionAuthority]]:
    """Two sessions of ``impl`` connected to each other over loopback."""

    for sessions in _linked(impl):
        yield sessions.owner, sessions.peer


@pytest.fixture
def listener(impl: str) -> Iterator[TransportSessionAuthority]:
    endpoint = free_endpoint()
    session = open_session(impl, listen=(endpoint,))
    try:
        yield session
    finally:
        session.close()


def open_native(impl: str, **config) -> NativeTransport:
    """The adapter of ``impl`` with no authority in front of it.

    The authority refuses some inputs before the adapter is asked and turns
    what an adapter raises into its own outcome, so a test of what the two
    adapters agree on has to reach them directly. ``config`` overrides fields
    of the product's default configuration. The class assertion of
    ``open_session`` applies here too: every adapter built without the
    authority in this suite comes through this function.
    """

    native = build_native_transport(replace(_default_config(), **config), implementation=impl)
    expected = "RustTransport" if impl == "rust" else "PythonTransport"
    if type(native).__name__ != expected:
        native.close()
        pytest.fail(f"a {impl} adapter was requested; built {type(native).__name__}")
    return native


@pytest.fixture
def native(impl: str) -> Iterator[NativeTransport]:
    session = open_native(impl)
    try:
        yield session
    finally:
        session.close()
