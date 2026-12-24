"""Confirm the target of an Agent move and talk to it over an encrypted channel.

One move has one channel and one content key. Each direction is one unbroken
sequence of blocks. Consecutive blocks of one kind form a message and ``last``
ends it. A caller that hits ``MoveChannelBroken`` gives up the whole move; a new
attempt needs a new operation ID. Both ends call ``close`` when the move ends,
fails or is cancelled.

The source sends one block and then waits for the first reply; content follows
only after it. That first block can come from a recorded move, and a recording
fails at the source's second block at the latest. Until the source's second block
has opened, the target writes nothing, also not the new operation ID, reserves
nothing, stops nothing and does not report the move as received. It closes the
channel if that block does not come in time.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

MAX_MOVE_BLOCK_BYTES = 768_000
MAX_MOVE_BLOCKS = 1 << 20


class MoveRefusal(StrEnum):
    NOT_SIGNED_IN = "not-signed-in"
    NO_ORGANISATION = "no-organisation"
    AUTHORITY_UNREACHABLE = "authority-unreachable"
    THIS_DEVICE = "this-device"
    NOT_YOUR_DEVICE = "not-your-device"
    DEVICE_REMOVED = "device-removed"
    UPGRADE_NEEDED = "upgrade-needed"


_ADVICE = {
    MoveRefusal.NOT_SIGNED_IN: "this device is not signed in; sign in and try again",
    MoveRefusal.NO_ORGANISATION: "this device is in no organisation; add both devices to one organisation first",
    MoveRefusal.AUTHORITY_UNREACHABLE: (
        "the organisation could not confirm your devices just now; "
        "check that its authority device is online and try again"
    ),
    MoveRefusal.THIS_DEVICE: "the Agent is already on this device; choose another device",
    MoveRefusal.NOT_YOUR_DEVICE: (
        "no organisation of this device lists that device as yours; "
        "sign in there with the same account and join the same organisation"
    ),
    MoveRefusal.DEVICE_REMOVED: "that device was removed from the organisation; add it again or choose another device",
    MoveRefusal.UPGRADE_NEEDED: "this device needs a newer version to move Agents; upgrade it and try again",
}


class MoveRefused(Exception):
    """Nothing was moved. ``reason`` says why and the text says what to do."""

    def __init__(self, reason: MoveRefusal) -> None:
        super().__init__(_ADVICE[reason])
        self.reason = reason


class MoveChannelBroken(Exception):
    """The move cannot continue on this channel. The text never quotes content."""

    def __init__(self) -> None:
        super().__init__("the encrypted channel of this move is broken; start the move again")


@dataclass(frozen=True, slots=True)
class OwnDevice:
    """Another active device of the signed-in user with its keys from the confirmed roster."""

    device_id: str
    uid: str
    master_public: str
    server_public: str
    space_id: str
    tailnet_id: str
    revision: str
    tailnet_revision: int
    local_device_id: str
    local_master_public: str
    local_server_public: str


@dataclass(frozen=True, slots=True)
class DeviceRosters:
    """What the authority devices confirmed just now.

    ``complete`` is false when any organisation gave no usable answer.
    ``removed`` only chooses the wording of a refusal.
    """

    uid: str | None
    device_id: str
    in_organisation: bool = False
    complete: bool = False
    views: tuple[Mapping[str, Any], ...] = ()
    removed: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class MoveBlock:
    kind: str
    data: bytes = field(repr=False)
    last: bool


class RosterReader(Protocol):
    def __call__(self, space_id: str | None = None) -> DeviceRosters: ...


class MoveKeyPort(Protocol):
    """Hand one content key to another device of the same user."""

    def seal_move_key(self, params: Mapping[str, Any], *, deadline: float | None = None) -> dict[str, Any]: ...

    def open_move_key(self, params: Mapping[str, Any], *, deadline: float | None = None) -> dict[str, Any]: ...


class MoveChannel(Protocol):
    @property
    def peer(self) -> OwnDevice: ...

    def seal(self, kind: str, data: bytes, *, last: bool) -> bytes: ...

    def open(self, block: bytes) -> MoveBlock:
        """Open the next block; anything else breaks the channel. Callers take turns."""
        ...

    def open_reply(self, candidates: Iterable[bytes]) -> MoveBlock:
        """Open the one reply that is the next block and ignore the others; none breaks the channel."""
        ...

    def finish(self) -> None:
        """Confirm that the last received message is complete; the target needs more than the first block."""
        ...

    def close(self) -> None:
        """Drop the keys of this end, from any thread; every later use fails."""
        ...


class DeviceMovePort(Protocol):
    def check(self, device_id: str) -> OwnDevice: ...

    def offer(self, operation_id: str, device_id: str) -> tuple[bytes, MoveChannel]:
        """Check the target again and return the sealed key for it with the source end."""
        ...

    def accept(self, operation_id: str, offer: bytes) -> MoveChannel:
        """Check the source and return the target end, once per operation ID.

        The caller refuses an ID it has stored before, so that one move does not land
        twice after a restart. It stores a new ID once the source's second block has opened.
        """
        ...


__all__ = [
    "MAX_MOVE_BLOCKS", "MAX_MOVE_BLOCK_BYTES", "DeviceMovePort", "DeviceRosters", "MoveBlock", "MoveChannel",
    "MoveChannelBroken", "MoveKeyPort", "MoveRefusal", "MoveRefused", "OwnDevice", "RosterReader",
]
