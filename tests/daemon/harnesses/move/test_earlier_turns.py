"""Which records of a device prove that a member has already talked (#2719)."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.harness_homes.turns import earlier_turns
from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator, DeliveryCustodyFacade, DeliveryLifecycle, InboxMessage, InboxReadProjection,
    MemoryDeliveryTransport,
)
from mobe.core.runtime.ports.interface import MoveError
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.inbox.authority.full_writer.support import _actor_host, _Events

AGENT = SimpleNamespace(actor="worker", uri="agent:owner:node:a.worker", created_at_ms=100)
NAMED = "agent:owner:node:worker"
MAIN = HarnessLaunchSpec("claude", "worker", True, session_ref="talk")
HELPER = HarnessLaunchSpec("pi", "worker", True, member="helper", session_ref="talk")


@pytest.fixture
def inbox(tmp_path):
    database = tmp_path / "inbox.sqlite3"
    coordinator = DeliveryCustodyCoordinator(database, MemoryDeliveryTransport(), _Events(), actor_host=_actor_host())
    try:
        yield DeliveryCustodyFacade(coordinator, database)
    finally:
        assert coordinator.drain(5).complete


def asked(tmp_path, spec, *, entry=AGENT.uri, agent=AGENT):
    return earlier_turns(InboxReadProjection(tmp_path / "inbox.sqlite3"), agent, entry, (NAMED,))(spec)


def received(inbox, recipient):
    message = InboxMessage("m1", "c1", "user:owner", recipient, b'{"message":"hello"}', "message",
                           DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=10, idempotency_key="k1")
    assert inbox.receive(message).acknowledged


def ended(inbox, actor, member, at_ms=200):
    inbox.complete_member_turns(actor, member, "launch", ["report"], status="completed", at_ms=at_ms, starts={}, delivery_id="")


@pytest.mark.parametrize("recipient", [AGENT.uri, NAMED])
def test_a_handled_message_counts_and_a_waiting_one_does_not(inbox, tmp_path, recipient):
    assert asked(tmp_path, MAIN) is False
    received(inbox, recipient)
    assert asked(tmp_path, MAIN) is False
    assert inbox.ack(recipient, "m1").acknowledged
    assert asked(tmp_path, MAIN) is True


@pytest.mark.parametrize("actor", [AGENT.uri, NAMED, f"{NAMED}@helper", f"{AGENT.uri}@helper"])
def test_a_finished_turn_of_a_terminal_counts_for_its_member_only(inbox, tmp_path, actor):
    terminal = replace(HELPER, headless=False)
    assert asked(tmp_path, terminal) is False
    ended(inbox, actor, "helper")
    assert asked(tmp_path, terminal) is True
    assert asked(tmp_path, HELPER) is True
    assert asked(tmp_path, replace(terminal, member="other")) is False
    assert asked(tmp_path, replace(MAIN, headless=False)) is False


def test_the_records_of_an_earlier_agent_with_the_same_name_do_not_count(inbox, tmp_path):
    ended(inbox, NAMED, "worker", at_ms=99)
    assert asked(tmp_path, MAIN) is False
    ended(inbox, NAMED, "helper", at_ms=100)
    assert asked(tmp_path, HELPER) is True


def test_a_member_without_a_terminal_that_gets_no_messages_of_its_own_has_no_record(inbox, tmp_path):
    received(inbox, NAMED)
    assert inbox.ack(NAMED, "m1").acknowledged
    assert asked(tmp_path, HELPER) is None
    assert asked(tmp_path, HELPER, entry="helper") is True
    assert asked(tmp_path, MAIN, entry="helper") is None


def test_records_that_cannot_be_read_do_not_say_no(tmp_path):
    with pytest.raises(MoveError, match="cannot be read"):
        asked(tmp_path, MAIN)
