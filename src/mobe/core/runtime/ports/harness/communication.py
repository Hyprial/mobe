"""Single-flight local channel. Both sides enforce the same bounded framing."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import sys
from time import monotonic

from mobe.kernel import MAX_FRAME_BYTES, current_uid

LEASE_SECONDS = 30
PROOF_SECONDS = 5
PROMPT = "Check your Mobe inbox."


def wire_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def command(endpoint: Path) -> list[str]:
    return [sys.executable, "-I", "-m", "mobe.core.edge.adapters.harness.external", str(endpoint)]


def host_path(endpoint: Path) -> Path:
    return endpoint.with_name("h-" + endpoint.name)


def local_user(peer):
    return not peer.uid_unreadable and (
        peer.uid == current_uid() if peer.uid is not None else peer.same_user_enforced
    )


def _object(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("Ambiguous frame")
    return row


def _read(stream, size, until, ready):
    data = bytearray()
    while len(data) < size:
        left = until - monotonic()
        if left <= 0 or not ready():
            raise EOFError
        stream.settimeout(min(left, .15))
        try:
            chunk = stream.recv(min(size - len(data), 65536))
        except TimeoutError:
            continue
        if not chunk:
            raise EOFError
        data.extend(chunk)
    return bytes(data)


def receive(stream, *, timeout: float, ready: Callable[[], bool]) -> dict:
    until = monotonic() + timeout
    size = int.from_bytes(_read(stream, 4, until, ready), "big")
    if not 0 < size <= MAX_FRAME_BYTES:
        raise ValueError("Invalid packet length")
    raw = _read(stream, size, until, ready)
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    if type(value) is not dict:
        raise ValueError("Expected an object")
    return value


def send(stream, message):
    data = wire_bytes(message)
    if len(data) > MAX_FRAME_BYTES:
        raise ValueError("Response too large")
    stream.settimeout(5)
    stream.sendall(len(data).to_bytes(4, "big") + data)
