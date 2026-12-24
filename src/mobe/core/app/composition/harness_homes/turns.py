"""Whether the records of this device show that a member has already talked, for a move.

Two records tell, both in the message store and for every harness:

- A finished turn of a member that runs in a terminal. The terminals of Claude, Codex
  and Pi all report it.
- A handled message, for the entry member and for a member with an address of its own.
  A message is marked as handled after its turn. A few are marked without one, for
  example a message that was taken back, so the answer can be yes too early. Then one
  message to the member is enough to move it.

Neither is written by a start without a message. The history of session references is,
and so is the time of the last activity, so they are not used.

A member without a terminal that is not the entry gets its work from another member.
No record names it then, and the answer is None.

Records older than the agent belong to an earlier one with the same name.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable
from typing import Protocol

from mobe.core.runtime.ports.interface import MoveError
from mobe.kernel import HarnessLaunchSpec, canonical_agent_uri, member_actor_uri, parse_agent_uri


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
        named = spec.member if spec.member not in (None, *own) else None
        is_entry = entry in (own if named is None else (named,))
        actors = addresses if named is None else (*addresses, *(_member_address(address, named) for address in addresses))
        recipients = (*(addresses if is_entry else ()), *actors[len(addresses):])
        try:
            talked = reads.has_talked(
                actors=actors, members=own if named is None else (named,), recipients=recipients, since_ms=created_at_ms)
        except sqlite3.Error as error:
            raise MoveError(f"The records of earlier turns cannot be read: {error}") from error
        return talked or (None if spec.headless and not is_entry else False)

    return has_talked


def _member_address(address: str, member: str) -> str:
    parts = parse_agent_uri(address)
    if parts is None:
        return member_actor_uri(address, member)
    owner, machine, actor = parts
    return canonical_agent_uri(owner, machine, member_actor_uri(actor, member))
