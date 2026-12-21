"""Results of deliveries that outlived their actor generation (#1657).

A new generation cannot take over a retry result. It is settled only when every
message is still held or has a terminal record; then the I/O worker is free again.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.domain.messaging.inbox.actor import DeliveryCustodyCoordinator
from mobe.core.domain.messaging.inbox.contracts.ports import (
    AcceptCustodyCommand,
    RetryCustodyCommand,
    RetryDueCommand,
    SubmissionCompleted,
    SubmitMessageCommand,
)
from mobe.core.engine import ActorState, AdmissionResult
from mobe.kernel.impl.contracts.ports import PortAdmission

from ..support import (
    _UNBUDGETED_RESTART_WAIT_SECONDS,
    _Events,
    _OnlineTransport,
    _actor_host,
    _message,
    _wait_until,
)

_EXPIRY = 1_000


class _HeldTransport(_OnlineTransport):
    """Deliveries wait for ``release``; each native call is recorded on entry."""

    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()

    def deliver(self, message) -> bool:  # type: ignore[no-untyped-def]
        super().deliver(message)
        assert self.release.wait(10.0)
        return True


class _Bench:
    def __init__(self, root: Path) -> None:
        self.database = root / "inbox.sqlite3"
        self.events, self.transport = _Events(), _HeldTransport()
        self.coordinator = DeliveryCustodyCoordinator(
            self.database, self.transport, self.events, actor_host=_actor_host(),
            completion_deadline=0.05, completion_backoff=(0.005,),
        )

    def command(self, command) -> None:  # type: ignore[no-untyped-def]
        assert self.coordinator.submit(command) is PortAdmission.ACCEPTED

    def finished(self, correlation: str) -> bool:
        return any(
            getattr(event, "correlation_id", None) == correlation
            and type(event).__name__.endswith("Completed")
            for event in self.events.snapshot()
        )

    def hold(self, name: str, *, expires_at_ms: int | None = _EXPIRY) -> None:
        """Queue one message for its own recipient without sending it."""

        self.command(SubmitMessageCommand(
            f"submit-{name}", self.message(name, expires_at_ms), now_ms=10, defer_direct=True
        ))
        _wait_until(lambda: self.finished(f"submit-{name}"))

    @staticmethod
    def message(name: str, expires_at_ms: int | None = None):  # type: ignore[no-untyped-def]
        return replace(
            _message(name), recipient=f"agent:owner:node-b:{name}", expires_at_ms=expires_at_ms
        )

    def retry(self, correlation: str, now_ms: int, kind=RetryDueCommand) -> None:  # type: ignore[no-untyped-def]
        self.command(kind(
            correlation, self.coordinator.generation, self.coordinator.version, now_ms
        ))

    def restart(self) -> None:
        assert self.coordinator._cell.tell(object()) is AdmissionResult.ACCEPTED
        _wait_until(
            lambda: self.coordinator.generation == 2
            and self.coordinator._cell.snapshot().state is ActorState.RUNNING,
            timeout=_UNBUDGETED_RESTART_WAIT_SECONDS,
        )

    def sql(self, statement: str, *values: object) -> list[tuple[object, ...]]:
        connection = sqlite3.connect(self.database, timeout=5.0)
        try:
            with connection:
                return connection.execute(statement, values).fetchall()
        finally:
            connection.close()

    def terminal(self) -> dict[object, object]:
        return dict(self.sql("SELECT message_id, state FROM delivery_status"))  # type: ignore[arg-type]

    def deliver_free(self) -> None:
        self.command(SubmitMessageCommand("free", self.message("free")))
        _wait_until(lambda: any(
            isinstance(event, SubmissionCompleted) and event.correlation_id == "free"
            and event.result.accepted and not event.result.queued
            for event in self.events.snapshot()
        ))


@pytest.fixture
def bench(tmp_path: Path):  # type: ignore[no-untyped-def]
    bench = _Bench(tmp_path)
    yield bench
    bench.transport.release.set()
    assert bench.coordinator.drain(5.0).complete


def test_expired_messages_of_an_old_generation_free_their_workers(bench: _Bench) -> None:
    names = [f"old-{index}" for index in range(4)]
    for index, name in enumerate(names):
        bench.hold(name)
        bench.retry(f"retry-{name}", 11 + index)
        _wait_until(lambda name=name: name in bench.transport.deliveries)
    bench.restart()
    bench.retry("expire", _EXPIRY + 1)
    _wait_until(lambda: bench.finished("expire"))
    assert bench.sql("SELECT COUNT(*) FROM outbox") == [(0,)]

    bench.transport.release.set()
    bench.deliver_free()
    assert sorted(bench.transport.deliveries) == ["free", *names]
    assert bench.coordinator.drain(5.0).complete
    assert {name: bench.terminal()[name] for name in names} == dict.fromkeys(names, "expired")


def test_an_expired_mailbox_row_frees_its_worker(bench: _Bench) -> None:
    bench.command(AcceptCustodyCommand(
        "accept", bench.message("old", _EXPIRY), mailbox_node="node-a", now_ms=10
    ))
    _wait_until(lambda: bench.finished("accept"))
    bench.retry("retry-old", 11, RetryCustodyCommand)
    _wait_until(lambda: bench.transport.deliveries == ["old"])
    bench.restart()
    bench.retry("expire", _EXPIRY + 1, RetryCustodyCommand)
    _wait_until(lambda: bench.sql("SELECT COUNT(*) FROM custody") == [(0,)])

    bench.transport.release.set()
    assert bench.coordinator.drain(5.0).complete
    assert bench.transport.deliveries == ["old"]
    assert bench.terminal() == {"old": "expired"}


def test_a_batch_of_held_and_expired_messages_is_settled(bench: _Bench) -> None:
    bench.hold("expired")
    bench.hold("held", expires_at_ms=None)
    bench.retry("retry-both", 11)
    _wait_until(lambda: bench.transport.deliveries == ["expired"])
    bench.restart()
    bench.sql("UPDATE outbox SET next_attempt_ms = ? WHERE message_id = 'held'", 10**15)
    bench.retry("expire", _EXPIRY + 1)
    _wait_until(lambda: bench.terminal() == {"expired": "expired"})

    bench.transport.release.set()
    assert bench.coordinator.drain(5.0).complete
    assert bench.transport.deliveries == ["expired", "held"]
    assert bench.sql("SELECT message_id FROM outbox") == [("held",)]
    assert bench.terminal() == {"expired": "expired"}


def test_a_missing_row_without_a_terminal_record_keeps_the_result(bench: _Bench) -> None:
    bench.hold("lost")
    bench.hold("held", expires_at_ms=None)
    bench.retry("retry-both", 11)
    _wait_until(lambda: bench.transport.deliveries == ["lost"])
    bench.restart()
    bench.sql("UPDATE outbox SET next_attempt_ms = ?", 10**15)
    bench.sql("DELETE FROM outbox WHERE message_id = 'lost'")

    bench.transport.release.set()
    bench.deliver_free()
    assert not bench.coordinator.drain(0.3).complete
    bench.sql(
        "INSERT INTO delivery_status (message_id, sender, recipient, state, holder, reason,"
        " recorded_at_ms, purge_after_ms) VALUES ('lost', 's', 'r', 'expired', 'n', 'TEST', 1, ?)",
        10**15,
    )
    assert bench.coordinator.drain(5.0).complete
    assert sorted(bench.transport.deliveries) == ["free", "held", "lost"]
