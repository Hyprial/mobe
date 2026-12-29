"""Bounded frame format for the plaintext exchanged inside device seals."""

import base64
import hashlib
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

PROTOCOL = "mobe.conversation-sync.v1"
CHUNK_BYTES = 64 * 1024
MAX_CHUNKS = 128
MAX_DELTA_BYTES = CHUNK_BYTES * MAX_CHUNKS
MAX_CATALOG_ENTRIES = 4096
MAX_CATALOG_BYTES = 512 * 1024
MAX_VECTOR_BYTES = 64 * 1024
MAX_FRAME_BYTES = 96 * 1024
MAX_PACKET_BYTES = 256 * 1024
MAX_REPLIES = MAX_CHUNKS * 4
MAX_NAME_BYTES = 512
_TOKEN = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_CONFLICT_OPERATIONS = ("conflict", "conflict_probe", "conflict_confirm")


class InvalidFrame(ValueError):
    """The authenticated exchange is invalid or exceeds its limits."""


def name(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value.encode()) <= MAX_NAME_BYTES


def token(value: object) -> bool:
    return isinstance(value, str) and _TOKEN.fullmatch(value) is not None


def encode(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def encode_bytes(value: bytes, limit: int) -> str:
    if not isinstance(value, bytes) or len(value) > limit:
        raise InvalidFrame("payload exceeds limit")
    return base64.b64encode(value).decode("ascii")


def decode_bytes(value: object, limit: int) -> bytes:
    if not isinstance(value, str) or len(value) > 4 * ((limit + 2) // 3):
        raise InvalidFrame("invalid encoded payload")
    result = base64.b64decode(value, validate=True)
    if len(result) > limit:
        raise InvalidFrame("payload exceeds limit")
    return result


@dataclass(frozen=True, slots=True)
class Challenge:
    org: str
    sender: str
    recipient: str
    instance: str
    nonce: str
    operation: str
    conversation: str | None = None

    @property
    def control(self) -> bool:
        return self.operation in _CONFLICT_OPERATIONS

    def frame(self, body: object, *, responder: str | None = None) -> bytes:
        result = encode([
            PROTOCOL, self.org, self.sender, self.recipient, self.instance, self.nonce,
            self.operation, self.conversation, responder, body,
        ])
        if len(result) > MAX_FRAME_BYTES:
            raise InvalidFrame("frame exceeds limit")
        return result


def read_frame(data: bytes) -> tuple[Challenge, str | None, object]:
    if len(data) > MAX_FRAME_BYTES:
        raise InvalidFrame("frame exceeds limit")
    frame = json.loads(data)
    if not isinstance(frame, list) or len(frame) != 10:
        raise InvalidFrame("invalid frame layout")
    proto, org, sender, recipient, instance, nonce, op, conversation, responder, body = frame
    if (
        proto != PROTOCOL
        or not all(map(name, (org, sender, recipient)))
        or not token(instance) or not token(nonce)
        or op not in ("catalog", "delta", *_CONFLICT_OPERATIONS)
        or (not name(conversation) if op == "delta" else conversation is not None)
        or (responder is not None and not token(responder))
    ):
        raise InvalidFrame("invalid frame context")
    return Challenge(org, sender, recipient, instance, nonce, op, conversation), responder, body


def read_catalog(data: bytes) -> list[str]:
    catalog = json.loads(data)
    if (
        not isinstance(catalog, list)
        or len(catalog) > MAX_CATALOG_ENTRIES
        or not all(map(name, catalog))
        or len(set(catalog)) != len(catalog)
    ):
        raise InvalidFrame("invalid conversation catalog")
    return catalog


def read_instances(value: object) -> set[str]:
    if not isinstance(value, list) or not 2 <= len(value) <= MAX_REPLIES or not all(map(token, value)):
        raise InvalidFrame("invalid conflict notice")
    instances = set(value)
    if len(instances) != len(value):
        raise InvalidFrame("duplicate instance in conflict notice")
    return instances


def _chunk_count(size: int) -> int:
    return max(1, (size + CHUNK_BYTES - 1) // CHUNK_BYTES)


def chunks(data: bytes | None, limit: int) -> Iterator[list | None]:
    if data is None or len(data) > limit:
        yield None
        return
    digest = hashlib.sha256(data).hexdigest()
    size = len(data)
    count = _chunk_count(size)
    for index in range(count):
        part = data[index * CHUNK_BYTES:(index + 1) * CHUNK_BYTES]
        yield [index, count, size, digest, encode_bytes(part, CHUNK_BYTES)]


def assemble(bodies: Iterable[object], limit: int) -> bytes:
    expected = None
    parts: dict[int, bytes] = {}
    for body in bodies:
        if not isinstance(body, list) or len(body) != 5:
            raise InvalidFrame("invalid chunk layout")
        index, count, size, digest, encoded = body
        if (
            type(index) is not int or type(count) is not int or type(size) is not int
            or not 0 <= size <= limit
            or not 0 <= index < count <= MAX_CHUNKS or count != _chunk_count(size)
            or not isinstance(digest, str) or not _DIGEST.fullmatch(digest)
        ):
            raise InvalidFrame("invalid chunk metadata")
        metadata = count, size, digest
        if expected is not None and expected != metadata:
            raise InvalidFrame("mixed snapshots")
        expected = metadata
        part = decode_bytes(encoded, CHUNK_BYTES)
        if len(part) != min(CHUNK_BYTES, size - index * CHUNK_BYTES):
            raise InvalidFrame("invalid chunk length")
        if index in parts and parts[index] != part:
            raise InvalidFrame("conflicting duplicate chunk")
        parts[index] = part
    if expected is None or len(parts) != expected[0]:
        raise InvalidFrame("incomplete snapshot")
    data = b"".join(parts[index] for index in range(expected[0]))
    if hashlib.sha256(data).hexdigest() != expected[2]:
        raise InvalidFrame("snapshot digest mismatch")
    return data
