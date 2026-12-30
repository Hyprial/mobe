"""Do not replay uncertain prompts or let a stale connection notice delivery."""

from threading import Event
from types import SimpleNamespace

import pytest

from .test_wire import wait_for


class Client:
    def __init__(self):
        self.sent = []
        self.interrupted = Event()

    def close(self):
        self.interrupted.set()

    def hello(self):
        return SimpleNamespace(core=SimpleNamespace(id="core"))

    def terminal_send(self, ref, message):
        self.sent.append((ref, message))
        assert self.interrupted.wait(5)
        raise RuntimeError("uncertain")


@pytest.fixture
def pump():
    from mobe.core.app.terminals.connector.external.notices import Prompts

    wire = Client()
    route = SimpleNamespace(online=True, status=None, allowed=True)
    process = Prompts(active=lambda: route.online, status=lambda: route.status,
                      needed=lambda batch: route.allowed and "delivery" in batch,
                      client=lambda: wire, observation=SimpleNamespace(core_id="core", ref="ref"))
    try:
        yield process, wire, route
    finally:
        process.close()


def test_idle_before_prompt_and_uncertain_receipt_cannot_trigger_a_replay(pump):
    process, wire, route = pump
    process.hint("delivery")
    route.status = "blocked", "question", 100
    process.hint("delivery")
    assert not wire.sent
    route.status = "idle", None, 200
    wait_for(lambda: wire.sent)
    process.cancel()
    wait_for(lambda: not process._running)
    assert wire.sent == [("ref", "Check your Mobe inbox.")]
    assert wire.interrupted.is_set()


@pytest.mark.parametrize("lost", ["host", "delivery", "core", "recipient"])
def test_only_live_pending_authorized_deliveries_are_eligible(pump, lost):
    process, wire, route = pump
    route.status = "idle", None, 200
    if lost == "host":
        route.online = False
    if lost == "delivery":
        route.allowed = False
    if lost == "core":
        wire.hello = lambda: SimpleNamespace(core=SimpleNamespace(id="other"))
    process.hint("other" if lost == "recipient" else "delivery")
    wait_for(lambda: not process._running)
    assert not wire.sent

def test_cancel_during_busy_state_cannot_submit_to_a_new_host(pump):
    process, wire, route = pump
    route.status = "blocked", "question", 100
    busy = Event()

    def read():
        busy.set()
        return route.status

    process._status = read
    process.hint("delivery")
    assert busy.wait(3)
    process.cancel()
    route.status = "idle", None, 200
    wait_for(lambda: not process._running)
    assert not wire.sent
