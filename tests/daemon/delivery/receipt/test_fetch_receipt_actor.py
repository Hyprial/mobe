import threading
from types import SimpleNamespace

import pytest

from mobe.core.engine import AdmissionResult, turn_observer
from mobe.kernel import ActorSpec
from mobe.core.domain.messaging.inbox.tracking.fetch_receipts import FetchReceiptPublisher


def test_slow_receipt_push_does_not_hold_fetch_caller(actor_host):
    entered, release = threading.Event(), threading.Event()
    sent = []

    def put(key, payload):
        entered.set()
        assert release.wait(3)
        sent.append((key, payload))

    publisher = FetchReceiptPublisher(
        SimpleNamespace(put=put), actor_host=actor_host, capacity=1
    )
    message = SimpleNamespace(sender="agent:owner:node:sender", message_id="message")
    try:
        assert publisher.submit(message) is AdmissionResult.ACCEPTED
        assert entered.wait(1)
        assert publisher.submit(message) is AdmissionResult.ACCEPTED
        assert publisher.submit(message) is AdmissionResult.OVERLOADED
        assert not publisher.close(0.01)
    finally:
        release.set()
        assert publisher.close(2)
    assert len(sent) == 2
    assert publisher.projection().rejected == 1


def test_a_receipt_is_sent_outside_every_actor_turn(actor_host):
    turns, during_send = [], []
    running = threading.local()
    installed = turn_observer._wrapper

    def observe(name, handler):
        handler = handler if installed is None else installed(name, handler)

        def turn(command):
            running.actor = name
            turns.append(name)
            try:
                return handler(command)
            finally:
                running.actor = None

        return turn

    def put(_key, _payload):
        during_send.append(getattr(running, "actor", None))

    message = SimpleNamespace(sender="sender", message_id="message")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(turn_observer, "_wrapper", observe)
        control = actor_host.spawn(
            ActorSpec(name="control", handler_factory=lambda: lambda _command: put("", b""))
        )
        publisher = FetchReceiptPublisher(SimpleNamespace(put=put), actor_host=actor_host)
        control.tell(object())
        assert control.drain(2).complete
        assert publisher.submit(message) is AdmissionResult.ACCEPTED
        assert publisher.close(2)
    assert turns == ["control"]
    assert during_send == ["control", None]
    assert publisher.projection().published == 1


def test_failed_hint_is_visible_and_next_receipt_still_runs(actor_host):
    def put(key, payload):
        raise OSError("native send unavailable")

    publisher = FetchReceiptPublisher(SimpleNamespace(put=put), actor_host=actor_host)
    publisher.submit(SimpleNamespace(sender="sender", message_id="message"))
    assert publisher.close(2)
    assert publisher.projection().failed == 1
    assert publisher.projection().published == 0


def test_a_native_panic_is_counted_and_the_next_receipt_still_runs(actor_host):
    class NativePanic(BaseException):
        pass

    sent, events = [], []

    def put(key, payload):
        if not events:
            raise NativePanic("native send panicked")
        sent.append((key, payload))

    publisher = FetchReceiptPublisher(
        SimpleNamespace(put=put),
        actor_host=actor_host,
        logger=lambda _level, _component, event, **fields: events.append((event, fields["errorType"])),
    )
    message = SimpleNamespace(sender="sender", message_id="message")
    assert publisher.submit(message) is AdmissionResult.ACCEPTED
    assert publisher.submit(message) is AdmissionResult.ACCEPTED
    assert publisher.close(2)
    assert events == [("inbox.fetch_receipt.publish_failed", "NativePanic")]
    assert len(sent) == 1
    projection = publisher.projection()
    assert (projection.accepted, projection.published, projection.failed) == (2, 1, 1)


def test_failed_hint_retains_original_diagnostic_event(actor_host):
    events = []

    def put(_key, _payload):
        raise OSError("native send unavailable")

    publisher = FetchReceiptPublisher(
        SimpleNamespace(put=put),
        actor_host=actor_host,
        logger=lambda level, component, event, **fields: events.append(
            (level, component, event, fields)
        ),
    )
    publisher.submit(SimpleNamespace(sender="sender", message_id="message"))
    assert publisher.close(2)
    assert events == [
        ("warn", "inbox", "inbox.fetch_receipt.publish_failed", {
            "messageId": "message", "skipped": 0,
            "errorType": "OSError", "detail": "native send unavailable",
        }),
    ]
