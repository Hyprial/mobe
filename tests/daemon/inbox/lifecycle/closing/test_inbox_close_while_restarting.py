"""A daemon that ends while its inbox actor restarts still finishes the inbox (#2876).

An actor that restarts refuses every command, the close too.  ``shutdown`` used to
give up there: nothing waited for what was already accepted, and the storage of the
next generation stayed open.

Each case stops the actor right after ``shutdown``, as the end of the process does,
and then reads the database.  The contents come first and the answer of ``shutdown``
second: an error alone would not show that something is missing.

Events hold the restart, not a delay: the next generation is built only once the
drain waits for it, so the close is always refused and a second failure always
happens inside the drain.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from mobe.core.domain.messaging.alarm import Alarm
from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    MemoryDeliveryTransport,
)
from mobe.core.domain.messaging.inbox.actor import DeliveryCustody, InboxAuthorityUnavailable
from mobe.core.domain.messaging.inbox.contracts.ports import (
    EmitAlarmCommand,
    ReceiveMessageCommand,
    SubmitMessageCommand,
)
from mobe.core.engine import STATE_AUTHORITY, ActorState, SupervisionPolicy
from mobe.kernel import PortAdmission
from tests.daemon.inbox.authority.full_writer.support import _Events, _message, _wait_until
from tests.support.actor_hosts import new_actor_host

_SENDER = "agent:owner:node-b:alice"
_LIMIT = 10.0


@dataclass(frozen=True)
class _Step:
    """A command that waits for its own event, then breaks the actor or just ends."""

    correlation_id: str
    breaks: bool = True
    started: threading.Event = field(default_factory=threading.Event)
    may_end: threading.Event = field(default_factory=threading.Event)


class _Inbox:
    def __init__(self, database: Path, max_restarts: int) -> None:
        self.database = database
        self.restarting, self.may_restart = threading.Event(), threading.Event()
        self.ended = False
        self.while_draining: Callable[[], None] = self.may_restart.set
        self.coordinator = DeliveryCustodyCoordinator(
            database,
            MemoryDeliveryTransport(),
            _Events(),
            actor_host=new_actor_host(
                policies={
                    STATE_AUTHORITY: SupervisionPolicy(
                        max_restarts=max_restarts,
                        restart_window=600.0,
                        base_backoff=0.0,
                        max_backoff=0.0,
                        jitter_ratio=0.0,
                    )
                }
            ),
            node_id="node-b",
        )
        self.facade = DeliveryCustodyFacade(self.coordinator, database, timeout=_LIMIT)

    def break_with(self, *waiting: object) -> None:
        """Break the actor while the *waiting* commands queue behind the broken one."""

        first = _Step("first")
        self.coordinator._cell.tell(first)
        assert first.started.wait(_LIMIT)
        for command in waiting:
            if isinstance(command, _Step):
                self.coordinator._cell.tell(command)
            else:
                assert self.coordinator.submit(command) is PortAdmission.ACCEPTED
        first.may_end.set()

    def restart_with(self, *waiting: object) -> None:
        self.break_with(*waiting)
        assert self.restarting.wait(_LIMIT)
        assert self.state() is ActorState.RESTART_PENDING

    def state(self) -> ActorState:
        return self.coordinator._cell.snapshot().state

    def close(self) -> Exception | None:
        try:
            self.facade.shutdown()
        except (RuntimeError, TimeoutError) as error:
            return error
        return None

    def end(self) -> Exception | None:
        """End as the daemon does: close the inbox, note an error, go on to the exit."""

        error = self.close()
        self.exit()
        return error

    def exit(self) -> None:
        """Stop the actor; a generation that is still being built must fail first, not run."""

        self.ended = True
        self.may_restart.set()
        assert self.coordinator._cell.stop(_LIMIT)

    def rows(self, table: str) -> int:
        with closing(sqlite3.connect(self.database)) as observer:
            return observer.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


@pytest.fixture
def inbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[_Inbox]:
    handle, build = DeliveryCustody._handle, DeliveryCustody.__init__
    opened = _Inbox(tmp_path / "inbox.sqlite3", getattr(request, "param", 3))
    wait_idle = opened.coordinator._wait_state_idle

    def build_when_allowed(self: DeliveryCustody, *args: object, **options: object) -> None:
        opened.restarting.set()
        assert opened.may_restart.wait(3 * _LIMIT)
        if opened.ended:
            raise RuntimeError("the daemon has ended")
        build(self, *args, **options)

    def handle_step(self: DeliveryCustody, command: object) -> None:
        if not isinstance(command, _Step):
            return handle(self, command)
        command.started.set()
        assert command.may_end.wait(3 * _LIMIT)
        if command.breaks:
            raise RuntimeError("the inbox actor breaks")

    def wait_idle_in_drain(deadline: float) -> bool:
        action, opened.while_draining = opened.while_draining, lambda: None
        action()
        return wait_idle(deadline)

    monkeypatch.setattr(DeliveryCustody, "__init__", build_when_allowed)
    monkeypatch.setattr(DeliveryCustody, "_handle", handle_step)
    monkeypatch.setattr(opened.coordinator, "_wait_state_idle", wait_idle_in_drain)
    yield opened
    opened.exit()


def test_a_close_during_a_restart_ends_well(inbox: _Inbox) -> None:
    inbox.restart_with(ReceiveMessageCommand("receive", _message("m-1"), None))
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
    inbox.facade._timeout = 0.1
    inbox.while_draining = lambda: None
    inbox.restart_with(ReceiveMessageCommand("receive", _message("m-1"), None))
    assert "did not drain before its deadline" in str(inbox.end())


def test_a_message_accepted_between_the_refused_close_and_the_drain_is_stored(
    inbox: _Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    drain, answers = inbox.coordinator.drain, []

    def drain_once_the_actor_is_back(timeout: float) -> object:
        inbox.may_restart.set()
        _wait_until(lambda: inbox.state() is ActorState.RUNNING)
        command = ReceiveMessageCommand("receive", _message("m-1"), None)
        answers.append(inbox.coordinator.submit(command))
        return drain(timeout)

    monkeypatch.setattr(inbox.coordinator, "drain", drain_once_the_actor_is_back)
    inbox.restart_with()
    assert inbox.end() is None
    assert answers == [PortAdmission.ACCEPTED]
    assert inbox.rows("inbox") == 1


def test_a_message_that_comes_while_the_drain_waits_is_refused(inbox: _Inbox) -> None:
    """The actor runs again and is busy, so only the drain can be the reason."""

    busy, refused = _Step("busy", breaks=False), []

    def receive_while_busy() -> None:
        inbox.may_restart.set()
        assert busy.started.wait(_LIMIT)
        assert inbox.state() is ActorState.RUNNING
        with pytest.raises(InboxAuthorityUnavailable, match="closing") as error:
            inbox.facade.receive(_message("m-1"))
        refused.append(error.value)
        busy.may_end.set()

    inbox.while_draining = receive_while_busy
    inbox.restart_with(busy)
    assert inbox.end() is None
    assert len(refused) == 1
    assert inbox.rows("inbox") == 0


def test_a_second_close_is_fine(inbox: _Inbox) -> None:
    inbox.restart_with()
    assert inbox.close() is None
    assert inbox.end() is None


def _break_again(inbox: _Inbox) -> _Step:
    """A second failure that only the drain lets happen."""

    again = _Step("again")

    def let_it_break() -> None:
        assert not again.started.is_set()
        inbox.may_restart.set()
        assert again.started.wait(_LIMIT)
        again.may_end.set()

    inbox.while_draining = let_it_break
    return again


def test_a_command_that_fails_during_the_drain_is_reported(inbox: _Inbox) -> None:
    """The actor restarts once more and empties its mailbox; the failed command is gone."""

    again = _break_again(inbox)
    inbox.restart_with(again, ReceiveMessageCommand("receive", _message("m-1"), None))
    error = inbox.end()
    assert again.started.is_set()
    assert inbox.rows("inbox") == 1
    assert "work it had accepted was lost" in str(error)


@pytest.mark.parametrize("inbox", [1], indirect=True)
def test_an_actor_that_fails_for_good_during_the_drain_is_reported(inbox: _Inbox) -> None:
    again = _break_again(inbox)
    inbox.restart_with(again, ReceiveMessageCommand("receive", _message("m-1"), None))
    error = inbox.end()
    assert again.started.is_set()
    assert inbox.rows("inbox") == 0
    assert "work it had accepted was lost" in str(error)


@pytest.mark.parametrize("inbox", [0], indirect=True)
def test_an_actor_that_failed_for_good_is_reported(inbox: _Inbox) -> None:
    inbox.break_with(ReceiveMessageCommand("receive", _message("m-1"), None))
    _wait_until(lambda: inbox.state() is ActorState.QUARANTINED)
    assert "work it had accepted was lost" in str(inbox.end())


@pytest.mark.parametrize("inbox", [0], indirect=True)
def test_another_drain_does_not_hide_an_actor_that_failed_for_good(
    inbox: _Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other drain runs whole while this one reads the state of the actor."""

    class _Cell:
        def __init__(self, cell: object) -> None:
            self._cell, self.reads = cell, 0

        def __getattr__(self, name: str) -> object:
            return getattr(self._cell, name)

        def snapshot(self) -> object:
            self.reads += 1
            if self.reads == 3:
                assert inbox.coordinator.drain(_LIMIT).complete
            return self._cell.snapshot()

    inbox.break_with()
    _wait_until(lambda: inbox.state() is ActorState.QUARANTINED)
    failed = inbox.coordinator.failed_commands
    cell = _Cell(inbox.coordinator._cell)
    monkeypatch.setattr(inbox.coordinator, "_cell", cell)
    assert inbox.coordinator.drain(_LIMIT).complete
    assert cell.reads > 3
    assert inbox.coordinator.lost_work_since(failed)
