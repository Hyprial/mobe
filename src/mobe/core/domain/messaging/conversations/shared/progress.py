# How far each reader is (design conversation-files-2026-12-24, 「消息状态」):
# - One entry per reader AND writing device.  A person reads on several devices,
#   and the store keeps one of two values written to a key at the same time, so
#   one key per person would lose what the other device had recorded.  With the
#   device in the key nobody else writes it, and a state is taken from all
#   entries of the reader together.  An Agent works only on the device its
#   address names, so it has one entry, unless that device gets a new ID.
# - The value: ``handled`` is, for each ``writer``, the number up to which all of
#   its messages are handled, but for those in ``skipped``: the reader's position
#   is past them and it is not done with them, because they were recalled, not
#   given out or not finished.  ``apart`` lists messages it is done with that the
#   count cannot say: a number before them is missing, or theirs was used twice.
#   ``working`` lists the messages an Agent started;
#   ``interrupted`` gives the reason for each one it started and did not finish;
#   ``told`` lists the interruptions of its own messages it is done with.
#   ``at`` is always 0: no time is stored, and none is used for a state.
# - This format was in no release and never on dev before ``skipped`` and
#   ``apart``, so an entry without them is not read.
# - Accepted limit: an entry has a largest size.  A reader that is done with the
#   newest of very many messages first fills ``skipped`` until ``done`` is
#   refused as too long; being done with older ones makes it shorter again.
#   One that is interrupted or replied to after the position passed it stays in
#   ``skipped``; nothing clears it.
# - A number is never passed over: the first one that is missing here or not yet
#   handled ends the count, so a message that comes late is not shown as read.
#   All messages of the writer count, also those the reader wrote or that are
#   not for it.
# - Accepted limits: a device that restored an old backup uses numbers again.  A
#   new message with such a number is still given to its reader but may show as
#   handled.  When the position could not be moved, or the index was made again,
#   a message that is done with may be given once more if its number is now used
#   twice: the file cannot say which of the two was meant.
# - Nothing moves back.  Interrupted is final for a message, also when later ones
#   are handled; only a reply is shown instead of it.  A start or an interruption
#   of a message that is handled, replied to or interrupted changes nothing.
# - The sender is told of an interruption because it is recorded, whatever the
#   message shows by then.  ``notice_id`` names it: the same after a restart, one
#   for each Agent, and no ID of a message.  It is given until the sender is done
#   with it, so it may come twice after a restart, with the same ID: a second
#   notice does no harm, a lost one does.
# - Working is shown only with a basis that the Agent's device is running: this
#   device wrote the entry, or ``Delivery`` says it is online.  Otherwise the
#   state is the one before, delivered.
# - What the file cannot know (arrived, waiting, undeliverable, online) comes
#   from ``Delivery``, which the composition passes in.  Without one every answer
#   is "not known" and a message stays saved.
"""The progress of readers and the states of a message that follow from it."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any, Protocol

from mobe.core.domain.messaging.conversations.ids import endpoint_key
from mobe.core.domain.messaging.conversations.shared.entries import (
    PROGRESS,
    Entry,
    State,
    entry_key,
    reader_key,
    same_person,
)
from mobe.core.domain.messaging.conversations.shared.failures import InvalidContent
from mobe.kernel import parse_agent_uri

NOTICE = "interruption"
WORKING, HANDLED, INTERRUPTED = "working", "handled", "interrupted"
INTERRUPTIONS = ("agent-stopped", "agent-failed", "mobe-restarted")


class Delivery(Protocol):
    """What the transport knows; None always means "not known"."""

    def state(self, conversation: str, message: str, recipient: str) -> State | None:
        """waiting, delivered or undeliverable; ``recipient`` is an address or the ID of the group."""

    def online(self, agent: str) -> bool | None:
        """Whether the device this Agent address names is connected."""

    def watch(self, changed: Callable[[str], None]) -> None:
        """Call ``changed`` with the conversation ID when an answer for it changes."""


class NothingKnown:
    """The answers of a device without a transport."""

    def state(self, conversation: str, message: str, recipient: str) -> State | None:
        return None

    def online(self, agent: str) -> bool | None:
        return None

    def watch(self, changed: Callable[[str], None]) -> None:
        return None


def progress_key(reader: str, device: str) -> str:
    return entry_key(PROGRESS, reader_key(reader), device)


def notice_id(message: str, agent: str) -> str:
    """The ID of the notice that this Agent was interrupted in this message."""

    return entry_key(NOTICE, message, reader_key(agent))


def check_step(reader: str, state: str, reason: str | None) -> None:
    """Refuse what ``done`` cannot record."""

    if state not in (WORKING, HANDLED, INTERRUPTED):
        raise InvalidContent("the state must be working, handled or interrupted")
    if (state == INTERRUPTED) != (reason is not None) or (reason is not None and reason not in INTERRUPTIONS):
        raise InvalidContent("an interruption, and nothing else, needs one of the known reasons")
    if state != HANDLED and parse_agent_uri(reader) is None:
        raise InvalidContent("only an Agent starts work on a message")


def blank(reader: str) -> dict[str, Any]:
    return {"kind": PROGRESS, "by": reader, "at": 0, "handled": {}, "working": [], "interrupted": {},
            "told": [], "skipped": [], "apart": []}


def after_step(before: Mapping[str, Any], message: str, state: str, reason: str | None) -> dict[str, Any]:
    """The entry once the reader started this message or was interrupted in it."""

    working = [item for item in before["working"] if item != message]
    if state == WORKING:
        return {**before, "working": [*working, message]}
    return {**before, "working": working, "interrupted": {**before["interrupted"], message: reason}}


def by_reader(entries: Iterable[Entry]) -> dict[str, list[Entry]]:
    """The entries of each reader, from all its devices, by ``reader_key``."""

    found: dict[str, list[Entry]] = {}
    for item in entries:
        found.setdefault(reader_key(item.by), []).append(item)
    return found


def interruptions(entries: Iterable[Entry]) -> dict[str, State]:
    """Every recorded interruption by the ID of its notice."""

    return {
        notice_id(message, item.by): State(INTERRUPTED, reason, item.by)
        for item in entries for message, reason in item.fields["interrupted"].items()
    }


def states(
    message: Entry, conversation: str, reading: Mapping[str, list[Entry]], answered: set[tuple[str, str]],
    device: str, delivery: Delivery,
) -> tuple[State, ...]:
    """The state for the other end, or for each Agent a group message mentions."""

    found: list[State] = []
    for who in _recipients(message, conversation):
        if (message.key, endpoint_key(who)) in answered:
            state = State("replied")
        else:
            state = _state(message, conversation, who, reading.get(reader_key(who), []), device, delivery)
        found.append(State(state.state, state.reason, who if parse_agent_uri(who) else None))
    return tuple(found)


def _recipients(message: Entry, conversation: str) -> tuple[str, ...]:
    if to := message.fields.get("to"):
        return (to,)
    agents = {
        reader_key(person): person for person in message.fields.get("mentions", ())
        if parse_agent_uri(person) and not same_person(person, message.by)
    }
    return tuple(agents.values()) or (conversation,)


def _state(
    message: Entry, conversation: str, who: str, mine: list[Entry], device: str, delivery: Delivery
) -> State:
    for item in mine:
        if reason := item.fields["interrupted"].get(message.key):
            return State(INTERRUPTED, reason)
    if any(_handled(message, item) for item in mine):
        return State(HANDLED if parse_agent_uri(who) else "read")
    working = [item for item in mine if message.key in item.fields["working"]]
    if working:
        here = any(item.key == progress_key(who, device) for item in working)
        return State(WORKING if here or delivery.online(who) else "delivered")
    return delivery.state(conversation, message.key, who) or State("saved")


def _handled(message: Entry, reading: Entry) -> bool:
    fields = reading.fields
    return message.fields["n"] <= fields["handled"].get(message.fields["writer"], 0) and (
        message.key not in fields["skipped"])
