"""Which records of a device prove that a member has already talked (#2719)."""

import time
from dataclasses import replace

import pytest

from mobe.core.app.composition.harness_homes.turns import earlier_turns
from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator, DeliveryCustodyFacade, DeliveryLifecycle, InboxMessage, InboxReadProjection,
    MemoryDeliveryTransport,
)
from mobe.core.runtime.ports.interface import MoveError
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.inbox.authority.full_writer.support import _actor_host, _Events

BY_ID = "agent:owner:node:a.worker"
NAMED = "agent:owner:node:worker"
MAIN = HarnessLaunchSpec("claude", "worker", True, session_ref="talk")
HELPER = HarnessLaunchSpec("pi", "worker", True, member="helper", session_ref="talk")
FORMS = ["helper", "worker@helper", f"{NAMED}@helper", f"{BY_ID}@helper"]
OTHER_AGENT = "agent:owner:old:one"


@pytest.fixture
def inbox(tmp_path):
    database = tmp_path / "inbox.sqlite3"
    coordinator = DeliveryCustodyCoordinator(database, MemoryDeliveryTransport(), _Events(), actor_host=_actor_host())
    try:
        yield DeliveryCustodyFacade(coordinator, database)
    finally:
        assert coordinator.drain(5).complete


def asked(tmp_path, spec, *, entry=BY_ID, since=100):
    records = InboxReadProjection(tmp_path / "inbox.sqlite3")
    return earlier_turns(records, name="worker", addresses=(BY_ID, NAMED), entry=entry, created_at_ms=since)(spec)


def received(inbox, recipient):
    message = InboxMessage("m1", "c1", "user:owner", recipient, b'{"message":"hello"}', "message",
                           DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=time.time_ns() // 1_000_000, idempotency_key="k1")
    assert inbox.receive(message).acknowledged


def ended(inbox, actor, member, at_ms=200):
    inbox.complete_member_turns(actor, member, "launch", ["report"], status="completed", at_ms=at_ms, starts={}, delivery_id="")


@pytest.mark.parametrize("recipient", [BY_ID, NAMED])
def test_a_handled_message_counts_and_a_waiting_one_does_not(inbox, tmp_path, recipient):
    assert asked(tmp_path, MAIN) is False
    received(inbox, recipient)
    assert asked(tmp_path, MAIN) is False
    assert inbox.ack(recipient, "m1").acknowledged
    assert asked(tmp_path, MAIN) is True


@pytest.mark.parametrize("actor", [BY_ID, NAMED, f"{NAMED}@helper", f"{BY_ID}@helper"])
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
    received(inbox, NAMED)
    assert inbox.ack(NAMED, "m1").acknowledged
    assert asked(tmp_path, MAIN) is True
    assert asked(tmp_path, MAIN, since=time.time_ns() // 1_000_000 + 60_000) is False


@pytest.mark.parametrize("entry", FORMS)
@pytest.mark.parametrize("form", FORMS)
def test_the_entry_finds_the_messages_to_the_agent_in_every_form(inbox, tmp_path, form, entry):
    spec = replace(HELPER, member=form)
    received(inbox, NAMED)
    assert asked(tmp_path, spec, entry=entry) is False
    assert inbox.ack(NAMED, "m1").acknowledged
    assert asked(tmp_path, spec, entry=entry) is True
    assert asked(tmp_path, MAIN, entry=entry) is None


@pytest.mark.parametrize("entry", ["worker", BY_ID, NAMED])
@pytest.mark.parametrize("form", [None, "worker", BY_ID, NAMED])
def test_the_main_member_is_the_entry_in_every_form(inbox, tmp_path, form, entry):
    received(inbox, BY_ID)
    assert inbox.ack(BY_ID, "m1").acknowledged
    assert asked(tmp_path, replace(MAIN, member=form), entry=entry) is True


@pytest.mark.parametrize("form", FORMS)
def test_another_member_finds_its_own_records_in_every_form(inbox, tmp_path, form):
    spec = replace(HELPER, member=form)
    assert asked(tmp_path, spec) is None
    received(inbox, f"{NAMED}@helper")
    assert inbox.ack(f"{NAMED}@helper", "m1").acknowledged
    assert asked(tmp_path, spec) is True
    assert asked(tmp_path, replace(HELPER, member=form.replace("helper", "other"))) is None


@pytest.mark.parametrize("stored", FORMS)
@pytest.mark.parametrize("form", FORMS)
def test_a_finished_turn_is_found_in_every_form(inbox, tmp_path, form, stored):
    ended(inbox, NAMED, stored)
    assert asked(tmp_path, replace(HELPER, member=form)) is True


def test_a_member_with_the_address_of_another_agent_has_only_the_records_of_that_address(inbox, tmp_path):
    spec = replace(HELPER, member=OTHER_AGENT)
    received(inbox, OTHER_AGENT)
    assert asked(tmp_path, spec) is None
    assert inbox.ack(OTHER_AGENT, "m1").acknowledged
    assert asked(tmp_path, spec) is True
    assert asked(tmp_path, HELPER) is None and asked(tmp_path, MAIN) is False


def test_a_member_without_a_terminal_that_gets_no_messages_of_its_own_has_no_record(inbox, tmp_path):
    received(inbox, NAMED)
    assert inbox.ack(NAMED, "m1").acknowledged
    assert asked(tmp_path, HELPER) is None
    assert asked(tmp_path, HELPER, entry="helper") is True
    assert asked(tmp_path, MAIN, entry="helper") is None


def test_records_that_cannot_be_read_do_not_say_no(tmp_path):
    with pytest.raises(MoveError, match="cannot be read"):
        asked(tmp_path, MAIN)
