"""Device admission and an encrypted, two-way channel for one move attempt.

The source sends its first block and waits for the target's authenticated reply
before sending a second block. Until that second block opens, the target cannot
reserve resources, record the operation, stop work or acknowledge receipt on
behalf of the move. The caller owns deadlines, closes both ends on every exit,
and durably claims the operation before its first business side effect.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

MAX_MOVE_BLOCK_BYTES = 768_000
MAX_MOVE_BLOCKS = 1 << 20
MAX_MOVE_REPLY_CANDIDATES = 64


class MoveRefusal(StrEnum):
    NOT_SIGNED_IN = "not-signed-in"
    NO_ORGANISATION = "no-organisation"
    AUTHORITY_UNREACHABLE = "authority-unreachable"
    THIS_DEVICE = "this-device"
    NOT_YOUR_DEVICE = "not-your-device"
    DEVICE_REMOVED = "device-removed"
    UPGRADE_NEEDED = "upgrade-needed"


_ADVICE = {
    MoveRefusal.NOT_SIGNED_IN: "Sign in on this device before trying the move again.",
    MoveRefusal.NO_ORGANISATION: "Add both devices to the same organisation before trying the move again.",
    MoveRefusal.AUTHORITY_UNREACHABLE: "The organisation could not confirm the devices. Check that its authority is online.",
    MoveRefusal.THIS_DEVICE: "This Agent is already on this device. Choose another device.",
    MoveRefusal.NOT_YOUR_DEVICE: "The organisation could not confirm that both devices belong to this account.",
    MoveRefusal.DEVICE_REMOVED: "The device was removed from the organisation. Add it again or choose another device.",
    MoveRefusal.UPGRADE_NEEDED: "Upgrade the device before trying the move again.",
}


class MoveRefused(Exception):
    """Device admission failed before the move could make any changes."""

    def __init__(self, reason: MoveRefusal) -> None:
        super().__init__(_ADVICE[reason])
        self.reason = reason


class MoveChannelBroken(Exception):
    """The move cannot continue on this channel."""

    def __init__(self) -> None:
        super().__init__("The encrypted channel of this move is broken.")


def move_failure(reason: str | None) -> MoveRefused | MoveChannelBroken:
    """Build a fixed, redacted error for the adapter."""
    return MoveChannelBroken() if reason is None else MoveRefused(MoveRefusal(reason))


@dataclass(frozen=True, slots=True)
class MoveLimits:
    max_block_bytes: int = MAX_MOVE_BLOCK_BYTES
    max_blocks: int = MAX_MOVE_BLOCKS
    max_reply_candidates: int = MAX_MOVE_REPLY_CANDIDATES

    def __post_init__(self) -> None:
        checks = (
            ("max_block_bytes", self.max_block_bytes, MAX_MOVE_BLOCK_BYTES),
            ("max_blocks", self.max_blocks, MAX_MOVE_BLOCKS),
            ("max_reply_candidates", self.max_reply_candidates, MAX_MOVE_REPLY_CANDIDATES),
        )
        for name, value, maximum in checks:
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError(f"{name} must be an integer between 1 and {maximum}")


class OwnDevice(Protocol):
    """The local and remote active devices as confirmed in one authority view."""

    @property
    def device_id(self) -> str: ...
    @property
    def uid(self) -> str: ...
    @property
    def master_public(self) -> str: ...
    @property
    def server_public(self) -> str: ...
    @property
    def space_id(self) -> str: ...
    @property
    def tailnet_id(self) -> str: ...
    @property
    def revision(self) -> str: ...
    @property
    def tailnet_revision(self) -> int: ...
    @property
    def local_device_id(self) -> str: ...
    @property
    def local_master_public(self) -> str: ...
    @property
    def local_server_public(self) -> str: ...


@dataclass(frozen=True, slots=True)
class DeviceRosters:
    """The current authority confirmations for this device.

    ``views`` holds only usable, freshly confirmed views. ``complete`` is false
    when any requested authority gave no usable answer. ``removed`` may refine
    the refusal when no confirmed view admits the peer.
    """

    uid: str | None
    device_id: str
    in_organisation: bool = False
    complete: bool = False
    views: tuple[Mapping[str, Any], ...] = ()
    removed: frozenset[str] = frozenset()


class MoveBlock(Protocol):
    @property
    def kind(self) -> str: ...
    @property
    def data(self) -> bytes: ...
    @property
    def last(self) -> bool: ...


class RosterReader(Protocol):
    def __call__(self, space_id: str | None = None) -> DeviceRosters: ...


class MoveKeyPort(Protocol):
    """Seal or open one move's content key in the confirmed device context."""

    def seal_move_key(self, params: Mapping[str, Any], *, deadline: float | None = None) -> dict[str, Any]: ...

    def open_move_key(self, params: Mapping[str, Any], *, deadline: float | None = None) -> dict[str, Any]: ...


class MoveChannel(Protocol):
    @property
    def peer(self) -> OwnDevice: ...

    def seal(self, kind: str, data: bytes, *, last: bool) -> bytes: ...

    def open(self, block: bytes) -> MoveBlock:
        """Authenticate the next block. Failure closes this end."""
        ...

    def open_reply(self, candidates: Iterable[bytes]) -> MoveBlock:
        """Open the next authenticated reply from a bounded set of candidates."""
        ...

    def finish(self) -> None:
        """Check that the received message has ended and the target confirmed the second block."""
        ...

    def close(self) -> None:
        """Release this end's key references from any thread and disable further use."""
        ...


class DeviceMovePort(Protocol):
    def check(self, device_id: str) -> OwnDevice: ...

    def offer(self, operation_id: str, device_id: str) -> tuple[bytes, MoveChannel]:
        """Check the target again and create the source end with a fresh key."""
        ...

    def accept(self, operation_id: str, offer: bytes) -> MoveChannel:
        """Recheck the source and open at most one live target end per operation."""
        ...


__all__ = [
    "MAX_MOVE_BLOCK_BYTES", "MAX_MOVE_BLOCKS", "MAX_MOVE_REPLY_CANDIDATES", "DeviceMovePort", "DeviceRosters",
    "MoveBlock", "MoveChannel", "MoveChannelBroken", "MoveKeyPort", "MoveLimits", "MoveRefusal", "MoveRefused",
    "OwnDevice", "RosterReader", "move_failure",
]
