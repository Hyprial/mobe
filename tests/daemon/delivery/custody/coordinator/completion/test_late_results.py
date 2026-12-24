"""Results of deliveries that outlived their actor generation (#1657).

A new generation always refuses an old retry result: a message that still has its
row is sent again, and one without a row was decided. So the result is settled as
soon as the database can be read, and the I/O worker is free again.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.domain.messaging.inbox.actor import DeliveryCustodyCoordinator
from mobe.core.domain.messaging.inbox.contracts.api import DeliveryLifecycle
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
_AFTER_RETENTION = 10**12
_WARNING = "inbox.old_result.rows_missing"


class _HeldTransport(_OnlineTransport):
    """Deliveries wait for ``release``; each native call is recorded on entry."""

    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()
        self.log: list[tuple[str, str]] = []

    def deliver(self, message) -> bool:  # type: ignore[no-untyped-def]
        self.log.append(("enter", message.message_id))
        super().deliver(message)
        assert self.release.wait(10.0)
        self.log.append(("leave", message.message_id))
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

    def hold(
        self, name: str, *, expires_at_ms: int | None = _EXPIRY, recipient: str | None = None
    ) -> None:
        """Queue one message, for its own recipient by default, without sending it."""

        message = self.message(name, expires_at_ms)
        if recipient is not None:
            message = replace(message, recipient=recipient)
        self.command(SubmitMessageCommand(f"submit-{name}", message, now_ms=10, defer_direct=True))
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


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if _WARNING in record.getMessage()]


def test_results_settle_after_the_terminal_records_were_purged(
    bench: _Bench, caplog: pytest.LogCaptureFixture
) -> None:
    names = [f"old-{index}" for index in range(4)]
    for index, name in enumerate(names):
        bench.hold(name)
        bench.retry(f"retry-{name}", 11 + index)
        _wait_until(lambda name=name: name in bench.transport.deliveries)
    bench.restart()
    for step, now_ms in (("expire", _EXPIRY + 1), ("purge", _AFTER_RETENTION)):
        bench.retry(step, now_ms)
        _wait_until(lambda step=step: bench.finished(step))
    assert bench.terminal() == {}

    bench.transport.release.set()
    bench.deliver_free()
    assert sorted(bench.transport.deliveries) == ["free", *names]
    assert bench.coordinator.drain(5.0).complete
    assert len(_warnings(caplog)) == 4


def test_a_mailbox_result_settles_after_its_terminal_record_was_purged(bench: _Bench) -> None:
    bench.command(AcceptCustodyCommand(
        "accept", bench.message("old", _EXPIRY), mailbox_node="node-a", now_ms=10
    ))
    _wait_until(lambda: bench.finished("accept"))
    bench.retry("retry-old", 11, RetryCustodyCommand)
    _wait_until(lambda: bench.transport.deliveries == ["old"])
    bench.restart()
    bench.retry("expire", _EXPIRY + 1, RetryCustodyCommand)
    _wait_until(lambda: bench.finished("expire"))
    assert bench.sql("SELECT COUNT(*) FROM custody") == [(0,)]
    bench.retry("purge", _AFTER_RETENTION)
    _wait_until(lambda: bench.finished("purge"))
    assert bench.terminal() == {}

    bench.transport.release.set()
    assert bench.coordinator.drain(5.0).complete
    assert bench.transport.deliveries == ["old"]


def test_a_missing_row_is_settled_and_logged(
    bench: _Bench, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    bench.hold("lost")
    bench.hold("held", expires_at_ms=None)
    bench.retry("retry-both", 11)
    _wait_until(lambda: bench.transport.deliveries == ["lost"])
    bench.restart()
    bench.sql("UPDATE outbox SET next_attempt_ms = ?", 10**15)
    bench.sql("DELETE FROM outbox WHERE message_id = 'lost'")

    bench.transport.release.set()
    assert bench.coordinator.drain(5.0).complete
    [warning] = _warnings(caplog)
    assert "lost" in warning and "held" not in warning
    assert bench.sql("SELECT message_id FROM outbox") == [("held",)]


def test_an_unreadable_database_keeps_the_result_for_a_later_offer(bench: _Bench) -> None:
    bench.hold("old", expires_at_ms=None)
    bench.retry("retry-old", 11)
    _wait_until(lambda: bench.transport.deliveries == ["old"])
    bench.restart()
    bench.sql("UPDATE outbox SET next_attempt_ms = ?", 10**15)
    worker, database = bench.coordinator._io_worker, bench.database
    bench.coordinator._database = database.with_name("unreadable.sqlite3")
    bench.transport.release.set()
    _wait_until(lambda: any(released.offered for released in worker._released.values()))
    threading.Event().wait(0.3)
    assert worker._pending == 1

    bench.coordinator._database = database
    _wait_until(lambda: worker._pending == 0)
    assert bench.transport.deliveries == ["old"]


def test_an_online_only_submit_still_answers_its_sender(
    bench: _Bench, caplog: pytest.LogCaptureFixture
) -> None:
    message = replace(bench.message("live"), lifecycle=DeliveryLifecycle.ONLINE_ONLY)
    bench.command(SubmitMessageCommand("live", message, now_ms=10))
    _wait_until(lambda: bench.transport.deliveries == ["live"])
    bench.restart()

    bench.transport.release.set()
    _wait_until(lambda: bench.finished("live"))
    assert bench.coordinator.drain(5.0).complete
    assert _warnings(caplog) == []


def test_a_quarantined_actor_does_not_hold_the_worker(bench: _Bench) -> None:
    bench.hold("old", expires_at_ms=None)
    bench.retry("retry-old", 11)
    _wait_until(lambda: bench.transport.deliveries == ["old"])
    bench.restart()
    cell = bench.coordinator._cell
    for generation in (3, 4):
        assert cell.tell(object()) is AdmissionResult.ACCEPTED
        _wait_until(lambda generation=generation: bench.coordinator.generation == generation
                    and cell.snapshot().state is ActorState.RUNNING, timeout=2.0)
    assert cell.tell(object()) is AdmissionResult.ACCEPTED
    _wait_until(lambda: cell.snapshot().state is ActorState.QUARANTINED, timeout=2.0)
    bench.sql("DELETE FROM outbox")

    bench.transport.release.set()
    _wait_until(lambda: bench.coordinator._io_worker._pending == 0)


def test_a_held_mailbox_row_is_settled_without_a_warning(
    bench: _Bench, caplog: pytest.LogCaptureFixture
) -> None:
    bench.command(AcceptCustodyCommand(
        "accept", bench.message("old"), mailbox_node="node-a", now_ms=10
    ))
    _wait_until(lambda: bench.finished("accept"))
    bench.retry("retry-old", 11, RetryCustodyCommand)
    _wait_until(lambda: bench.transport.deliveries == ["old"])
    bench.restart()

    bench.transport.release.set()
    assert bench.coordinator.drain(5.0).complete
    assert bench.sql("SELECT message_id FROM custody") == [("old",)]
    assert _warnings(caplog) == []


def test_settling_also_ends_a_receipt_the_old_actor_left_open(bench: _Bench) -> None:
    bench.hold("old", expires_at_ms=None)
    bench.retry("retry-old", 11)
    _wait_until(lambda: bench.transport.deliveries == ["old"])
    [released] = bench.coordinator._io_worker._released.values()
    token = released.request.receipt_token
    bench.coordinator._receipts.claim(token, 1)
    bench.restart()

    bench.transport.release.set()
    _wait_until(lambda: bench.coordinator._io_worker._pending == 0)
    assert bench.coordinator._receipts.is_settled(token)


def test_a_waiting_old_request_runs_once_after_the_result_before_it(bench: _Bench) -> None:
    recipient = "agent:owner:node-b:shared"
    for index, name in enumerate(("first", "second")):
        bench.hold(name, expires_at_ms=None, recipient=recipient)
        bench.retry(f"retry-{name}", 11 + index)
        _wait_until(lambda: bench.transport.deliveries == ["first"])
    _wait_until(lambda: bench.coordinator._io_worker._pending == 2)
    bench.restart()
    bench.sql("UPDATE outbox SET next_attempt_ms = ?", 10**15)
    assert bench.transport.log == [("enter", "first")]

    bench.transport.release.set()
    assert bench.coordinator.drain(5.0).complete
    assert bench.transport.log == [
        ("enter", "first"), ("leave", "first"), ("enter", "second"), ("leave", "second"),
    ]
