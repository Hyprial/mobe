# How far each reader is (design conversation-files-2026-12-24, 「消息状态」):
# - One entry per reader AND writing device.  A person reads on several devices,
#   and the store keeps one of two values written to a key at the same time, so
#   one key per person would lose what the other device had recorded.  With the
#   device in the key nobody else writes it, and a state is taken from all
#   entries of the reader together.  An Agent works only on the device its
#   address names, so it has one entry, unless that device gets a new ID.
# - The value: ``handled`` is, for each ``writer``, the number up to which all of
#   its messages are handled; ``working`` lists the messages an Agent started;
#   ``interrupted`` gives the reason for each one it started and did not finish;
#   ``told`` lists the interruptions of its own messages it is done with.
#   ``at`` is always 0: no time is stored, and none is used for a state.
# - A number is never passed over: the first one that is missing here or not yet
#   handled ends the count, so a message that comes late is not shown as read.
#   All messages of the writer count, also those the reader wrote or that are
#   not for it.  Accepted cost: a number that a device used again after an old
#   backup may show as handled too early.
# - Nothing moves back.  Interrupted is final for a message, also when later ones
#   are handled; only a reply says more.  A start or an interruption of a
#   message that is handled, replied to or interrupted changes nothing.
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
    same_reader,
)
from mobe.core.domain.messaging.conversations.shared.failures import InvalidContent
from mobe.kernel import parse_agent_uri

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


def check_step(reader: str, state: str, reason: str | None) -> None:
    """Refuse what ``done`` cannot record."""

    if state not in (WORKING, HANDLED, INTERRUPTED):
        raise InvalidContent("the state must be working, handled or interrupted")
    if (state == INTERRUPTED) != (reason is not None) or (reason is not None and reason not in INTERRUPTIONS):
        raise InvalidContent("an interruption, and nothing else, needs one of the known reasons")
    if state != HANDLED and parse_agent_uri(reader) is None:
        raise InvalidContent("only an Agent starts work on a message")


def blank(reader: str) -> dict[str, Any]:
    return {"kind": PROGRESS, "by": reader, "at": 0, "handled": {}, "working": [], "interrupted": {}, "told": []}


def after_step(before: Mapping[str, Any], message: str, state: str, reason: str | None) -> dict[str, Any]:
    """The entry once the reader started this message or was interrupted in it."""

    working = [item for item in before["working"] if item != message]
    if state == WORKING:
        return {**before, "working": [*working, message]}
    return {**before, "working": working, "interrupted": {**before["interrupted"], message: reason}}


def settled(message: Entry, reading: Iterable[Entry]) -> bool:
    """Whether these entries of one reader say that the message is handled or interrupted."""

    return any(_handled(message, item) or message.key in item.fields["interrupted"] for item in reading)


def states(
    message: Entry, conversation: str, reading: Iterable[Entry], answered: set[tuple[str, str]],
    device: str, delivery: Delivery,
) -> tuple[State, ...]:
    """The state for the other end, or for each Agent a group message mentions."""

    found: list[State] = []
    for who in _recipients(message, conversation):
        mine = [item for item in reading if same_reader(item.by, who)]
        if (message.key, endpoint_key(who)) in answered:
            state = State("replied")
        else:
            state = _state(message, conversation, who, mine, device, delivery)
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
    return message.fields["n"] <= reading.fields["handled"].get(message.fields["writer"], 0)
