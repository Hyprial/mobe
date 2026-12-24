"""Two owners pause the query handlers of one native session (#2144): neither lifts the pause of the other.

The authority pauses them with ``drain_queries`` until ``resume_queries``; a
reopen of the native session pauses them for itself. Both limits are 5 s in the
product. Here ``expire`` ends the limit of the first, and the second waits long
enough for every step a test makes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.transport.transport import ZenohConfig, ZenohTransport
from mobe.core.edge.adapters.transport.transport.session_recovery import reopen_native_once
from mobe.core.edge.adapters.transport.transport.zenoh import transport as transport_module
from mobe.kernel import AdmissionResult

WAIT = 20


class Pauses:
    def __init__(self, monkeypatch) -> None:
        self.native = ZenohTransport(ZenohConfig(listen=("tcp/127.0.0.1:0",)))
        self.dispatcher = self.native._query_dispatcher
        self.pool = ThreadPoolExecutor(4)
        self.held, self.expire, self.reopening = Event(), Event(), Event()
        self.entered, self.release = Event(), Event()
        self.opening, self.open = Event(), Event()
        self.reopen_seconds = 2.0 * WAIT
        quiesce, open_session = self.dispatcher.quiesce, transport_module.zenoh.open

        def limited(_timeout: float, *, hold: bool = False) -> bool:
            if hold:
                drained = quiesce(0.0, hold=True)
                self.held.set()
                return drained or not self.expire.wait(WAIT)
            quiesce(0.0)
            self.reopening.set()
            return quiesce(self.reopen_seconds)

        def opened(config):
            self.opening.set()
            assert self.open.wait(WAIT)
            return open_session(config)

        monkeypatch.setattr(self.dispatcher, "quiesce", limited)
        monkeypatch.setattr(transport_module.zenoh, "open", opened)

    def submit(self, handler: Callable[[object], None] = lambda _payload: None) -> AdmissionResult:
        return self.dispatcher.submit("pause/key", handler, None, SimpleNamespace(drop=lambda: None))

    def run_handler(self) -> None:
        def handler(_payload: object) -> None:
            self.entered.set()
            assert self.release.wait(2 * WAIT)

        assert self.submit(handler) is AdmissionResult.ACCEPTED
        assert self.entered.wait(WAIT)

    def reopen(self):
        return self.pool.submit(reopen_native_once, self.native)

    def close(self) -> None:
        for event in (self.expire, self.release, self.open):
            event.set()
        self.pool.shutdown(wait=True)
        self.native.close()


@pytest.fixture
def pauses(monkeypatch) -> Iterator[Pauses]:
    rig = Pauses(monkeypatch)
    try:
        yield rig
    finally:
        rig.close()


@pytest.mark.parametrize("reopen", ["waiting", "replacing"])
def test_a_drain_that_times_out_does_not_lift_the_pause_of_a_reopen(pauses: Pauses, reopen: str) -> None:
    pauses.run_handler()
    drain = pauses.pool.submit(pauses.native.drain_queries)
    assert pauses.held.wait(WAIT)
    reopened = pauses.reopen()
    assert pauses.reopening.wait(WAIT)
    if reopen == "replacing":
        pauses.release.set()
        assert pauses.opening.wait(WAIT)
    pauses.expire.set()
    with pytest.raises(TimeoutError, match="did not drain"):
        drain.result(WAIT)
    assert pauses.submit() is AdmissionResult.OVERLOADED
    pauses.native.resume_queries()
    assert pauses.submit() is AdmissionResult.OVERLOADED
    assert not reopened.done()
    pauses.release.set()
    pauses.open.set()
    assert reopened.result(WAIT) is True
    assert pauses.submit() is AdmissionResult.ACCEPTED


@pytest.mark.parametrize("replaced", [True, False], ids=["replaced", "handlers-still-run"])
def test_a_reopen_that_ends_first_does_not_lift_the_pause_of_a_drain(pauses: Pauses, replaced: bool) -> None:
    pauses.open.set()
    if not replaced:
        pauses.reopen_seconds = 0.0
        pauses.run_handler()
    drain = pauses.pool.submit(pauses.native.drain_queries)
    assert pauses.held.wait(WAIT)
    assert pauses.reopen().result(WAIT) is replaced
    assert pauses.submit() is AdmissionResult.OVERLOADED
    pauses.expire.set()
    if replaced:
        drain.result(WAIT)
    else:
        with pytest.raises(TimeoutError, match="did not drain"):
            drain.result(WAIT)
    assert pauses.submit() is AdmissionResult.OVERLOADED
    pauses.native.resume_queries()
    assert pauses.submit() is AdmissionResult.ACCEPTED
