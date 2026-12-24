"""A daemon that ends while its inbox actor restarts still finishes the inbox (#2876).

An actor that restarts refuses every command, the close too.  ``shutdown`` used to
give up there: nothing waited for what was already accepted, and the storage of the
next generation stayed open.

Each case stops the actor right after ``shutdown``, as the end of the process does,
and then reads the database.  The contents come first and the answer of ``shutdown``
second: an error alone would not show that something is missing.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pytest

from mobe.core.domain.messaging.alarm import Alarm
from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    MemoryDeliveryTransport,
)
from mobe.core.domain.messaging.inbox.actor import DeliveryCustody
from mobe.core.domain.messaging.inbox.contracts.ports import (
    EmitAlarmCommand,
    ReceiveMessageCommand,
    SubmitMessageCommand,
)
from mobe.core.engine import STATE_AUTHORITY, ActorState, SupervisionPolicy
from mobe.kernel import PortAdmission
from tests.daemon.inbox.authority.full_writer.support import _Events, _message, _wait_until
from tests.support.actor_hosts import new_actor_host

_RESTART_SECONDS = 0.5
_SENDER = "agent:owner:node-b:alice"


@dataclass(frozen=True)
class _Break:
    correlation_id: str = "break"


class _Inbox:
    def __init__(self, database: Path, max_restarts: int) -> None:
        self.database = database
        self.transport = MemoryDeliveryTransport()
        host = new_actor_host(
            policies={
                STATE_AUTHORITY: SupervisionPolicy(
                    max_restarts=max_restarts,
                    restart_window=10.0,
                    base_backoff=_RESTART_SECONDS,
                    max_backoff=_RESTART_SECONDS,
                    jitter_ratio=0.0,
                )
            }
        )
        self.coordinator = DeliveryCustodyCoordinator(
            database, self.transport, _Events(), actor_host=host, node_id="node-b"
        )
        self.facade = DeliveryCustodyFacade(self.coordinator, database, timeout=5.0)
        self.broken, self.may_break = threading.Event(), threading.Event()

    def restart_with(self, command: object | None = None) -> None:
        """Break the actor while *command* waits behind the broken one."""

        self.coordinator._cell.tell(_Break())
        assert self.broken.wait(5.0)
        if command is not None:
            assert self.coordinator.submit(command) is PortAdmission.ACCEPTED
        self.may_break.set()
        _wait_until(lambda: self.state() is not ActorState.RUNNING)

    def state(self) -> ActorState:
        return self.coordinator._cell.snapshot().state

    def end(self) -> Exception | None:
        """End as the daemon does: close the inbox, note an error, go on to the exit."""

        try:
            self.facade.shutdown()
        except (RuntimeError, TimeoutError) as error:
            return error
        finally:
            assert self.coordinator._cell.stop(5.0)
        return None

    def rows(self, table: str) -> int:
        with closing(sqlite3.connect(self.database)) as observer:
            return observer.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


@pytest.fixture
def inbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> _Inbox:
    handle = DeliveryCustody._handle
    opened = _Inbox(tmp_path / "inbox.sqlite3", getattr(request, "param", 3))

    def handle_or_break(self: DeliveryCustody, command: object) -> None:
        if isinstance(command, _Break):
            opened.broken.set()
            opened.may_break.wait(10.0)
            raise RuntimeError("the inbox actor breaks")
        handle(self, command)

    monkeypatch.setattr(DeliveryCustody, "_handle", handle_or_break)
    return opened


def test_a_close_during_a_restart_ends_well(inbox: _Inbox) -> None:
    inbox.restart_with()
    assert inbox.end() is None
    with pytest.raises(sqlite3.ProgrammingError):
        inbox.coordinator._active_handler._service._db.execute("SELECT 1")


def test_a_received_message_that_waits_is_stored(inbox: _Inbox) -> None:
    inbox.restart_with(ReceiveMessageCommand("receive", _message("m-1"), None))
    error = inbox.end()
    assert inbox.rows("inbox") == 1
    assert error is None


def test_a_message_to_send_that_waits_is_stored(inbox: _Inbox) -> None:
    inbox.restart_with(SubmitMessageCommand("submit", _message("m-1"), None))
    error = inbox.end()
    assert inbox.rows("outbox") == 1
    assert error is None


def test_a_failure_notice_that_waits_reaches_its_sender(inbox: _Inbox) -> None:
    alarm = Alarm("m-1", "m-1", "c1", _SENDER, "agent:owner:node-b:bob", "expired", "agent")
    inbox.restart_with(EmitAlarmCommand("alarm", alarm))
    error = inbox.end()
    assert len(inbox.facade.system_notices(_SENDER)) == 1
    assert error is None


def test_a_restart_that_takes_too_long_is_reported(inbox: _Inbox) -> None:
    inbox.facade._timeout = _RESTART_SECONDS / 5
    inbox.restart_with(ReceiveMessageCommand("receive", _message("m-1"), None))
    assert "did not drain before its deadline" in str(inbox.end())


def test_a_message_accepted_after_the_refused_close_is_stored(
    inbox: _Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The actor may be back before the drain starts; from the drain on it takes nothing."""

    drain, answers = inbox.coordinator.drain, []

    def submit(message_id: str) -> None:
        command = ReceiveMessageCommand(message_id, _message(message_id), None)
        answers.append(inbox.coordinator.submit(command))

    def drain_once_the_actor_is_back(timeout: float) -> object:
        _wait_until(lambda: inbox.state() is ActorState.RUNNING)
        submit("m-1")
        report = drain(timeout)
        submit("m-2")
        return report

    monkeypatch.setattr(inbox.coordinator, "drain", drain_once_the_actor_is_back)
    inbox.restart_with()
    assert inbox.end() is None
    assert answers == [PortAdmission.ACCEPTED, PortAdmission.CLOSING]
    assert inbox.rows("inbox") == 1


def test_a_second_close_is_fine(inbox: _Inbox) -> None:
    inbox.restart_with()
    inbox.facade.shutdown()
    assert inbox.end() is None


@pytest.mark.parametrize("inbox", [0], indirect=True)
def test_an_actor_that_failed_for_good_is_reported(inbox: _Inbox) -> None:
    inbox.restart_with(ReceiveMessageCommand("receive", _message("m-1"), None))
    assert inbox.state() is ActorState.QUARANTINED
    assert "failed for good" in str(inbox.end())


@pytest.mark.parametrize("inbox", [1], indirect=True)
def test_an_actor_that_fails_for_good_during_the_drain_is_reported(inbox: _Inbox) -> None:
    """Its mailbox is emptied then, which must not pass for finished work."""

    inbox.restart_with(_Break("break-again"))
    assert inbox.state() is ActorState.RESTART_PENDING
    assert "failed for good" in str(inbox.end())
