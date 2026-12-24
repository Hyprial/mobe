# Choices:
# - AES-256-GCM and HKDF-SHA256 come from the cryptography library.
# - Each end draws a random salt and derives its own sending key from the content key, its salt, the direction, the
#   operation and both devices. The nonce is the block's sequence number. A second end built from the same content key
#   therefore never repeats a key and nonce pair, also after a restart.
# - The sequence number is not on the wire. The receiver uses the one it expects, so a missing, repeated or swapped
#   block does not open. The sender cannot choose it either.
# - The first block that opens fixes the peer's salt for the rest of the move.
# - Every block of the source after its first one also authenticates the salt that the target drew for this run. The
#   source learns that salt from the first reply and can send nothing more before it. A recorded move therefore fails
#   at its second block, also at a target that restarted. The first block cannot be bound like this, so the target must
#   not act on it. The salt goes into the associated data and not into the key, so the key and nonce rules stay as above.
# - The user, the operation and both devices are part of the derivation, so another value of any of them gives another key.
# - Every failure, also one raised by the replies themselves, and close() drop the keys. The cipher is cleared inside
#   its holder too, because a raised error can still refer to that holder. Python cannot erase the bytes from memory.
# - An error can also refer to a frame that holds the key as an argument. without_key_frames() removes those, also from
#   a cancellation, which keeps its type.
# - A lock keeps two threads from using one number. It is not held while a caller waits for a reply, so close() is
#   never delayed by the network. A second lock lets one caller read at a time, from its first candidate to its block.
"""The two ends of one move's encrypted channel."""

from __future__ import annotations

from collections.abc import Iterable
import re
import secrets
import struct
from threading import Lock

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from mobe.core.runtime.ports.interface import (
    MAX_MOVE_BLOCK_BYTES, MAX_MOVE_BLOCKS, MoveBlock, MoveChannelBroken, OwnDevice,
)

KEY_BYTES = 32
_LABEL = "mobe-device-move/v1"
_HEADER = struct.Struct(">B32sBB")
_VERSION = 1
_TAG_BYTES = 16
_NOTHING = bytes(32)
_KIND = re.compile(r"[a-z][a-z0-9-]{0,31}")


def _fields(*values: str) -> bytes:
    encoded = [value.encode() for value in values]
    return b"".join(len(value).to_bytes(4, "big") + value for value in encoded)


def without_key_frames(error: BaseException) -> BaseException:
    """The error to raise instead of one that came from a frame with the key; another error's text could quote it."""
    if isinstance(error, Exception):
        return MoveChannelBroken()
    error.__cause__ = error.__context__ = None
    return error.with_traceback(None)


class _Direction:
    """The key, position and open message of one direction."""

    def __init__(self, secret: bytes, salt: bytes, context: bytes, confirms: bytes | None = _NOTHING) -> None:
        self.salt = salt
        self.confirms = confirms
        self._context = context
        self._aead: AESGCM | None = AESGCM(HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=context).derive(secret))
        self._next = 0
        self.open_kind: str | None = None

    def fits(self, kind: str) -> bool:
        answered = self._next == 0 or self.confirms is not None
        return answered and self._next < MAX_MOVE_BLOCKS and self.open_kind in (None, kind)

    @property
    def only_first_block(self) -> bool:
        return self._next < 2

    def _bound(self, header: bytes) -> bytes:
        confirmed = self.confirms if self._next and self.confirms is not None else _NOTHING
        return self._context + confirmed + header

    def advance(self, kind: str, last: bool) -> None:
        self._next += 1
        self.open_kind = None if last else kind

    def drop(self) -> None:
        self._aead = None

    def encrypt(self, header: bytes, data: bytes) -> bytes:
        if self._aead is None:
            raise MoveChannelBroken
        return self._aead.encrypt(self._next.to_bytes(12, "big"), data, self._bound(header))

    def decrypt(self, header: bytes, box: bytes) -> bytes:
        if self._aead is None:
            raise MoveChannelBroken
        return self._aead.decrypt(self._next.to_bytes(12, "big"), box, self._bound(header))


class EncryptedMoveChannel:
    def __init__(self, secret: bytes, operation_id: str, peer: OwnDevice, *, source: bool) -> None:
        if len(secret) != KEY_BYTES:
            raise MoveChannelBroken
        devices = (peer.local_device_id, peer.device_id) if source else (peer.device_id, peer.local_device_id)
        directions = ("to-target", "to-source") if source else ("to-source", "to-target")
        outgoing, incoming = (_fields(_LABEL, name, operation_id, peer.uid, *devices) for name in directions)
        self._peer = peer
        self._lock = Lock()
        self._reading = Lock()
        self._secret: bytes | None = secret
        self._incoming_context = incoming
        salt = secrets.token_bytes(32)
        self._source = source
        self._sending: _Direction | None = _Direction(secret, salt, outgoing, None if source else _NOTHING)
        self._expected = _NOTHING if source else salt
        self._receiving: _Direction | None = None

    @property
    def peer(self) -> OwnDevice:
        return self._peer

    def _break(self, *others: _Direction) -> MoveChannelBroken:
        for direction in (self._sending, self._receiving, *others):
            if direction is not None:
                direction.drop()
        self._secret = self._sending = self._receiving = None
        return MoveChannelBroken()

    def close(self) -> None:
        with self._lock:
            self._break()

    def seal(self, kind: str, data: bytes, *, last: bool) -> bytes:
        with self._lock:
            try:
                return self._next_sent(kind, data, last)
            except BaseException:
                self._break()
                raise

    def _next_sent(self, kind: str, data: bytes, last: bool) -> bytes:
        sending = self._sending
        if (
            sending is None or not isinstance(kind, str) or not isinstance(data, bytes)
            or _KIND.fullmatch(kind) is None or len(data) > MAX_MOVE_BLOCK_BYTES
            or not sending.fits(kind)
        ):
            raise MoveChannelBroken
        name = kind.encode()
        header = _HEADER.pack(_VERSION, sending.salt, bool(last), len(name)) + name
        box = sending.encrypt(header, data)
        sending.advance(kind, last)
        return header + box

    def _first_direction(self, salt: bytes) -> _Direction | BaseException:
        """Returns the error, because one raised in the handler would stay attached to the first with its frames."""
        try:
            return _Direction(self._secret, salt, self._incoming_context, self._expected)
        except BaseException as error:
            return without_key_frames(error)

    def _try(self, wire: bytes) -> tuple[_Direction, MoveBlock] | None:
        """Decrypt without changing the channel; ``None`` when this is not the next block from the peer."""
        if not isinstance(wire, bytes) or not _HEADER.size + _TAG_BYTES < len(wire) <= (
            _HEADER.size + 32 + MAX_MOVE_BLOCK_BYTES + _TAG_BYTES
        ):
            return None
        version, salt, last, length = _HEADER.unpack_from(wire)
        end = _HEADER.size + length
        header, box = wire[:end], wire[end:]
        kind = header[_HEADER.size:].decode("ascii", "replace")
        if (
            version != _VERSION or last > 1 or _KIND.fullmatch(kind) is None
            or not _TAG_BYTES <= len(box) <= MAX_MOVE_BLOCK_BYTES + _TAG_BYTES
        ):
            return None
        direction = self._receiving
        if direction is None:
            if self._secret is None:
                return None
            direction = self._first_direction(salt)
            if isinstance(direction, BaseException):
                raise direction
        elif salt != direction.salt:
            return None
        try:
            data = direction.decrypt(header, box)
        except InvalidTag:
            if direction is not self._receiving:
                direction.drop()
            return None
        return direction, MoveBlock(kind, data, bool(last))

    def open_reply(self, candidates: Iterable[bytes]) -> MoveBlock:
        try:
            with self._reading:
                return self._next_block(candidates)
        except BaseException:
            self.close()
            raise

    def _require_open(self) -> None:
        if self._sending is None:
            raise self._break()

    def _next_block(self, candidates: Iterable[bytes]) -> MoveBlock:
        with self._lock:
            self._require_open()
        for wire in candidates:
            with self._lock:
                self._require_open()
                opened = self._try(wire)
                if opened is None:
                    continue
                direction, block = opened
                if not direction.fits(block.kind):
                    raise self._break(direction)
                direction.advance(block.kind, block.last)
                self._receiving, self._secret = direction, None
                if self._source and self._sending is not None:
                    self._sending.confirms = direction.salt
                return block
        raise MoveChannelBroken

    def open(self, block: bytes) -> MoveBlock:
        return self.open_reply((block,))

    def finish(self) -> None:
        with self._lock:
            receiving = self._receiving
            if (
                receiving is None or receiving.open_kind is not None
                or (not self._source and receiving.only_first_block)
            ):
                raise self._break()


__all__ = ["KEY_BYTES", "EncryptedMoveChannel", "without_key_frames"]
