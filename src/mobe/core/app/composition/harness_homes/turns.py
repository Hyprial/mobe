"""Whether the records of this device show that a member has already talked, for a move.

Two records tell, both in the message store and for every harness:

- A finished turn of a member that runs in a terminal. The terminals of Claude, Codex
  and Pi all report it.
- A handled message, for the entry member and for a member with an address of its own.
  A message is marked as handled after its turn. A few are marked without one, for
  example a message that was taken back, so the answer can be yes too early. Then one
  message to the member is enough to move it. The row of a handled message stays: the
  store removes only messages that were not handled, and replaces a handled one only when
  the same message arrives again more than a day later.

Neither is written by a start without a message. The history of session references is,
and so is the time of the last activity, so they are not used.

A member without a terminal that is not the entry gets its work from another member.
No record names it then, and the answer is None.

Records older than the agent belong to an earlier one with the same name.

A member, and so the entry, can be given by its name or by its full address. Both are
reduced to the name first, and the records are searched for every form. The address of
another agent is searched for as it is.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable
from typing import Protocol

from mobe.core.runtime.ports.interface import MoveError
from mobe.kernel import HarnessLaunchSpec, canonical_agent_uri, member_actor_parts, member_actor_uri, parse_agent_uri


class TurnRecords(Protocol):
    """The read side of the message store."""

    def has_talked(
        self, *, actors: tuple[str, ...], members: tuple[str, ...], recipients: tuple[str, ...], since_ms: int,
    ) -> bool: ...


def earlier_turns(
    reads: TurnRecords, *, name: str, addresses: Iterable[str], entry: str, created_at_ms: int,
) -> Callable[[HarnessLaunchSpec], bool | None]:
    """``addresses`` are all addresses messages to the agent are stored under, ``entry`` is the entry member of its Cell."""
    addresses = tuple(addresses)
    own = (name, *addresses)

    def has_talked(spec: HarnessLaunchSpec) -> bool | None:
        named = _named(spec.member, own)
        is_entry = _named(entry, own) == named
        forms = () if named is None else _forms(named, own)
        recipients = (*(addresses if is_entry else ()), *forms)
        try:
            talked = reads.has_talked(
                actors=(*addresses, *forms), members=forms or own, recipients=recipients, since_ms=created_at_ms)
        except sqlite3.Error as error:
            raise MoveError(f"The records of earlier turns cannot be read: {error}") from error
        return talked or (None if spec.headless and not is_entry else False)

    return has_talked


def _named(member: str | None, own: tuple[str, ...]) -> str | None:
    """The name of a member given in any form, or None for the main one."""
    if member is None or member in own:
        return None
    address = parse_agent_uri(member)
    parts = member_actor_parts(member if address is None else address[2])
    if parts is None:
        return member
    agent = parts[0] if address is None else canonical_agent_uri(*address[:2], parts[0])
    return parts[1] if agent in own else member


def _forms(member: str, own: tuple[str, ...]) -> tuple[str, ...]:
    if parse_agent_uri(member) is not None:
        return (member,)
    return (member, *(_member_address(address, member) for address in own))


def _member_address(address: str, member: str) -> str:
    parts = parse_agent_uri(address)
    if parts is None:
        return member_actor_uri(address, member)
    owner, machine, actor = parts
    return canonical_agent_uri(owner, machine, member_actor_uri(actor, member))
