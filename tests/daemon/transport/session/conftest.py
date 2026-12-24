"""Fixtures shared by the transport authority tests."""

from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.transport.transport import session_recovery
from tests.daemon.transport.session.support import WAIT, Rig, release_all


@pytest.fixture
def rig():
    test = Rig()
    try:
        yield test
    finally:
        release_all(test.gates)
        for thread in test.threads:
            thread.join(WAIT)
            assert not thread.is_alive()
        if test.owner is not None:
            for _, reply in test.pairs:
                if test.owner.projection().pending < test.owner._capacity:
                    break
                assert reply.ready.wait(WAIT)
            test.owner.close(timeout=WAIT)


@pytest.fixture
def recovery_clock(monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(session_recovery, "time", SimpleNamespace(monotonic=lambda: clock.now))
    return clock
