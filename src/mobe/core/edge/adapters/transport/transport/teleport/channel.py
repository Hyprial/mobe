"""In-memory ends of one device move's encrypted block channel.

Each direction derives its key with a fresh salt and a context that includes
both devices and the operation. The receiver authenticates its expected sequence
number and the header. After the first reply, the source also authenticates the
target's salt. The target can therefore distinguish the second block of this
attempt from a recording of an earlier attempt. Closing releases references to
key material and ciphers. Python does not guarantee erasure of their memory.
"""

from __future__ import annotations

from asyncio import CancelledError
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from itertools import islice
import re
import secrets
import struct
from threading import Lock
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

KEY_BYTES = 32
_LABEL = "mobe-device-move/v1"
_HEADER = struct.Struct(">B32sBB")
_VERSION = 1
_TAG_BYTES = 16
_NO_CONFIRMATION = bytes(32)
_KIND = re.compile(r"[a-z][a-z0-9-]{0,31}")

Failure = Callable[[str | None], Exception]


class Limits(Protocol):
    @property
    def max_block_bytes(self) -> int: ...

    @property
    def max_blocks(self) -> int: ...

    @property
    def max_reply_candidates(self) -> int: ...


class _Peer(Protocol):
    @property
    def device_id(self) -> str: ...

    @property
    def local_device_id(self) -> str: ...

    @property
    def uid(self) -> str: ...


@dataclass(frozen=True, slots=True)
class _Block:
    kind: str
    data: bytes = field(repr=False)
    last: bool


class _Broken(Exception):
    """Internal signal handled before crossing the adapter boundary."""


def redacted_failure(error: BaseException, failure: Failure, reason: str | None = None) -> BaseException:
    if isinstance(error, CancelledError):
        return CancelledError()
    if isinstance(error, KeyboardInterrupt):
        return KeyboardInterrupt()
    if isinstance(error, SystemExit):
        return SystemExit(error.code if type(error.code) is int else None)
    return failure(reason)


def _fields(*values: str) -> bytes:
    encoded = (value.encode() for value in values)
    return b"".join(len(value).to_bytes(4, "big") + value for value in encoded)


class _Direction:
    def __init__(self, secret: bytes, salt: bytes, context: bytes, confirmation: bytes = _NO_CONFIRMATION) -> None:
        self.salt = salt
        self.context = context
        self.confirmation = confirmation
        self.index = 0
        self.open_kind: str | None = None
        derived = HKDF(algorithm=hashes.SHA256(), length=KEY_BYTES, salt=salt, info=context).derive(secret)
        self.cipher: AESGCM | None = AESGCM(derived)

    def fits(self, kind: str, max_blocks: int) -> bool:
        return self.index < max_blocks and self.open_kind in (None, kind)

    def advance(self, kind: str, last: bool) -> None:
        self.index += 1
        self.open_kind = None if last else kind

    def encrypt(self, header: bytes, data: bytes) -> bytes:
        if self.cipher is None:
            raise _Broken
        return self.cipher.encrypt(self.index.to_bytes(12, "big"), data, self._associated(header))

    def decrypt(self, header: bytes, box: bytes) -> bytes:
        if self.cipher is None:
            raise _Broken
        return self.cipher.decrypt(self.index.to_bytes(12, "big"), box, self._associated(header))

    def _associated(self, header: bytes) -> bytes:
        confirmation = self.confirmation if self.index else _NO_CONFIRMATION
        return self.context + confirmation + header


class EncryptedMoveChannel[Peer: _Peer]:
    def __init__(
        self, secret: bytes, operation_id: str, peer: Peer, *, source: bool, failure: Failure, limits: Limits,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        if len(secret) != KEY_BYTES:
            raise _Broken
        if source:
            devices = (peer.local_device_id, peer.device_id)
            outbound, inbound = "to-target", "to-source"
        else:
            devices = (peer.device_id, peer.local_device_id)
            outbound, inbound = "to-source", "to-target"
        outgoing = _fields(_LABEL, outbound, operation_id, peer.uid, *devices)
        self._incoming = _fields(_LABEL, inbound, operation_id, peer.uid, *devices)
        self._peer = peer
        self._source = source
        self._failure = failure
        self._limits = limits
        self._lock = Lock()
        self._reading = Lock()
        self._on_close = on_close
        self._secret: bytes | None = secret
        self._sending: _Direction | None = _Direction(secret, secrets.token_bytes(32), outgoing)
        self._receiving: _Direction | None = None

    @property
    def peer(self) -> Peer:
        return self._peer

    def _require_open(self) -> _Direction:
        if self._sending is None:
            raise _Broken
        return self._sending

    def _close_locked(self) -> None:
        for direction in (self._sending, self._receiving):
            if direction is not None:
                direction.cipher = None
        self._secret = None
        self._sending = self._receiving = None
        on_close, self._on_close = self._on_close, None
        if on_close is not None:
            on_close()

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def seal(self, kind: str, data: bytes, *, last: bool) -> bytes:
        with self._lock:
            try:
                return self._seal_next(kind, data, last)
            except BaseException as error:
                self._close_locked()
                failure = redacted_failure(error, self._failure)
        del kind, data, last
        raise failure

    def _seal_next(self, kind: str, data: bytes, last: bool) -> bytes:
        sending = self._require_open()
        received = self._receiving.index if self._receiving is not None else 0
        required = int(sending.index > 0) if self._source else 1 + int(sending.index > 0)
        if (
            received < required or not isinstance(kind, str) or _KIND.fullmatch(kind) is None
            or not isinstance(data, bytes) or len(data) > self._limits.max_block_bytes or type(last) is not bool
            or not sending.fits(kind, self._limits.max_blocks)
        ):
            raise _Broken
        name = kind.encode()
        header = _HEADER.pack(_VERSION, sending.salt, last, len(name)) + name
        wire = header + sending.encrypt(header, data)
        sending.advance(kind, last)
        return wire

    def open(self, block: bytes) -> _Block:
        return self.open_reply((block,))

    def open_reply(self, candidates: Iterable[bytes]) -> _Block:
        with self._reading:
            try:
                return self._open_next(candidates)
            except BaseException as error:
                self.close()
                failure = redacted_failure(error, self._failure)
        del candidates
        raise failure

    def _open_next(self, candidates: Iterable[bytes]) -> _Block:
        with self._lock:
            if self._source and self._require_open().index == 0:
                raise _Broken
            self._require_open()
        for wire in islice(candidates, self._limits.max_reply_candidates):
            with self._lock:
                sending = self._require_open()
                block = self._receive(wire, sending)
                if block is not None:
                    return block
        raise _Broken

    def _receive(self, wire: bytes, sending: _Direction) -> _Block | None:
        minimum = _HEADER.size + 1 + _TAG_BYTES
        maximum = _HEADER.size + 32 + _TAG_BYTES + self._limits.max_block_bytes
        if not isinstance(wire, bytes) or not minimum <= len(wire) <= maximum:
            return None
        version, salt, last, length = _HEADER.unpack_from(wire)
        if version != _VERSION or last > 1 or not 1 <= length <= 32:
            return None
        end = _HEADER.size + length
        header, box = wire[:end], wire[end:]
        kind = header[_HEADER.size:].decode("ascii", "replace")
        if _KIND.fullmatch(kind) is None or not _TAG_BYTES <= len(box) <= _TAG_BYTES + self._limits.max_block_bytes:
            return None
        if self._receiving is not None:
            direction = self._receiving
            if direction.salt != salt or direction.index >= self._limits.max_blocks:
                return None
            if not self._source and sending.index == 0:
                return None
        elif self._secret is not None:
            confirmation = _NO_CONFIRMATION if self._source else sending.salt
            direction = _Direction(self._secret, salt, self._incoming, confirmation)
        else:
            raise _Broken
        try:
            try:
                data = direction.decrypt(header, box)
            except InvalidTag:
                return None
            if not direction.fits(kind, self._limits.max_blocks):
                raise _Broken
            direction.advance(kind, bool(last))
            if self._source and self._receiving is None:
                sending.confirmation = salt
            self._receiving, self._secret = direction, None
            return _Block(kind, data, bool(last))
        finally:
            if direction is not self._receiving:
                direction.cipher = None

    def finish(self) -> None:
        with self._lock:
            receiving = self._receiving
            if (
                receiving is not None and receiving.open_kind is None
                and (self._source or receiving.index >= 2)
            ):
                return
            self._close_locked()
        raise self._failure(None)
