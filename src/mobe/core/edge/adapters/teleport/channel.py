# Choices:
# - AES-256-GCM and HKDF-SHA256 come from the cryptography library.
# - Each end draws a random salt and derives its own sending key from the content key, its salt, the direction, the
#   operation and both devices. The nonce is the block's sequence number. A second end built from the same content key
#   therefore never repeats a key and nonce pair, also after a restart.
# - The sequence number is not on the wire. The receiver uses the one it expects, so a missing, repeated or swapped
#   block does not open. The sender cannot choose it either.
# - The first block that opens fixes the peer's salt for the rest of the move.
# - Every failure drops the keys. A lock keeps two threads from using one number.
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
_KIND = re.compile(r"[a-z][a-z0-9-]{0,31}")


def _fields(*values: str) -> bytes:
    encoded = [value.encode() for value in values]
    return b"".join(len(value).to_bytes(4, "big") + value for value in encoded)


class _Direction:
    """The key, position and open message of one direction."""

    def __init__(self, secret: bytes, salt: bytes, context: bytes) -> None:
        self.salt = salt
        self._context = context
        self._aead = AESGCM(HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=context).derive(secret))
        self._next = 0
        self.open_kind: str | None = None

    def fits(self, kind: str) -> bool:
        return self._next < MAX_MOVE_BLOCKS and self.open_kind in (None, kind)

    def advance(self, kind: str, last: bool) -> None:
        self._next += 1
        self.open_kind = None if last else kind

    def encrypt(self, header: bytes, data: bytes) -> bytes:
        return self._aead.encrypt(self._next.to_bytes(12, "big"), data, self._context + header)

    def decrypt(self, header: bytes, box: bytes) -> bytes:
        return self._aead.decrypt(self._next.to_bytes(12, "big"), box, self._context + header)


class EncryptedMoveChannel:
    def __init__(self, secret: bytes, operation_id: str, peer: OwnDevice, *, source: bool) -> None:
        if len(secret) != KEY_BYTES:
            raise MoveChannelBroken
        devices = (peer.local_device_id, peer.device_id) if source else (peer.device_id, peer.local_device_id)
        directions = ("to-target", "to-source") if source else ("to-source", "to-target")
        outgoing, incoming = (_fields(_LABEL, name, operation_id, *devices) for name in directions)
        self._peer = peer
        self._lock = Lock()
        self._secret: bytes | None = secret
        self._incoming_context = incoming
        self._sending: _Direction | None = _Direction(secret, secrets.token_bytes(32), outgoing)
        self._receiving: _Direction | None = None

    @property
    def peer(self) -> OwnDevice:
        return self._peer

    def _break(self) -> MoveChannelBroken:
        self._secret = self._sending = self._receiving = None
        return MoveChannelBroken()

    def seal(self, kind: str, data: bytes, *, last: bool) -> bytes:
        with self._lock:
            sending = self._sending
            if (
                sending is None or _KIND.fullmatch(kind) is None or len(data) > MAX_MOVE_BLOCK_BYTES
                or not sending.fits(kind)
            ):
                raise self._break()
            name = kind.encode()
            header = _HEADER.pack(_VERSION, sending.salt, bool(last), len(name)) + name
            box = sending.encrypt(header, data)
            sending.advance(kind, last)
            return header + box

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
            direction = _Direction(self._secret, salt, self._incoming_context)
        elif salt != direction.salt:
            return None
        try:
            data = direction.decrypt(header, box)
        except InvalidTag:
            return None
        return direction, MoveBlock(kind, data, bool(last))

    def open_reply(self, candidates: Iterable[bytes]) -> MoveBlock:
        with self._lock:
            opened = next((found for wire in candidates if (found := self._try(wire)) is not None), None)
            if opened is None or not opened[0].fits(opened[1].kind):
                raise self._break()
            self._receiving, block = opened
            self._receiving.advance(block.kind, block.last)
            self._secret = None
            return block

    def open(self, block: bytes) -> MoveBlock:
        return self.open_reply((block,))

    def finish(self) -> None:
        with self._lock:
            if self._receiving is None or self._receiving.open_kind is not None:
                raise self._break()


__all__ = ["KEY_BYTES", "EncryptedMoveChannel"]
