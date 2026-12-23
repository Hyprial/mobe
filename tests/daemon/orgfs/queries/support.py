"""One node on the real transport authority over a native session that keeps its declarations."""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from mobe.core.edge.adapters.storage.replicated_spaces.storage.blobs import decode_chunk
from mobe.core.edge.adapters.storage.replicated_spaces.storage.blobs import encode_request as encode_blob_request
from mobe.core.edge.adapters.storage.replicated_spaces.sync.frames import (
    SyncFailure,
    SyncReply,
    SyncRequest,
    decode_reply,
    encode_request,
)
from mobe.core.runtime.ports import KeySpace

from ..binding.support import Native, Node, wait_until

KEYS = KeySpace()
BOB = "user:bob"
EVE = "user:eve"
WAIT = 10.0


def _matches(key: str, expression: str) -> bool:
    parts, wanted = key.split("/"), expression.split("/")
    return len(parts) == len(wanted) and all(want in ("*", part) for part, want in zip(parts, wanted))


class _Row:
    def __init__(self, rows: list[_Row], key: str, callback: Callable[..., Any]) -> None:
        self.rows, self.key, self.callback = rows, key, callback
        rows.append(self)

    def close(self) -> None:
        if self in self.rows:
            self.rows.remove(self)


class Wire(Native):
    """Keeps subscriptions and query handlers; ``refuse`` makes a declaration fail."""

    def __init__(self) -> None:
        super().__init__()
        self.handlers: list[_Row] = []
        self.subscribers: list[_Row] = []
        self.refuse: Callable[[str], bool] = lambda _key: False
        self.on_query: Callable[[str, bytes], Sequence[Any]] = lambda _key, _payload: ()

    def _add(self, rows: list[_Row], key: str, callback: Callable[..., Any]) -> _Row:
        if self.refuse(key):
            raise OSError("declaration refused")
        return _Row(rows, key, callback)

    def subscribe(self, key: str, callback: Callable[..., Any]) -> _Row:
        return self._add(self.subscribers, key, callback)

    def declare_query_handler(self, key: str, handler: Callable[..., Any]) -> _Row:
        return self._add(self.handlers, key, handler)

    def query(self, key: str, payload: bytes, **_options: object) -> Sequence[Any]:
        return self.on_query(key, payload)

    def reconfigure_connect(self, _endpoints: object) -> None:
        """A rebuilt session has none of the earlier declarations."""

        self.handlers.clear()
        self.subscribers.clear()

    def ask(self, key: str, payload: bytes | None) -> list[bytes]:
        return [
            bytes(body)
            for row in tuple(self.handlers) if _matches(key, row.key)
            for _key, body in row.callback(key, payload)
        ]

    def send(self, key: str, payload: bytes) -> int:
        rows = [row for row in tuple(self.subscribers) if _matches(key, row.key)]
        for row in rows:
            row.callback(SimpleNamespace(key=key, payload=payload, kind="put"))
        return len(rows)


class Serving:
    """A bound node that other nodes ask, with the frames checked as a requester checks them."""

    def __init__(self, state_dir: Path, **options: Any) -> None:
        self.wire = Wire()
        self.node = Node(state_dir.resolve(), native=self.wire)
        self.options = options

    def bind(self) -> Serving:
        self.node.bind(**self.options)
        return self

    @property
    def runtime(self) -> Any:
        return self.node.runtime

    def space(self, name: str, *members: str, text: str = "") -> str:
        """A space with one document ``note.md`` and the given members."""

        space = self.node.create(name)
        for member in members:
            self.runtime.facade.invite(space, member)
        if text:
            self.runtime.facade.write_text(space, "note.md", text)
        if self.node.transport is not None:
            assert self.runtime._mesh(space) is not None  # noqa: SLF001 - bound before it is asked
        return space

    def document(self, space: str) -> str:
        vectors = self.runtime.facade._registry(space).vectors  # noqa: SLF001 - ids on the wire
        return next(item for item in vectors if item.startswith("doc-"))

    def pull(self, space: str, author: str = BOB, documents: Sequence[str] = ()) -> SyncReply | SyncFailure | None:
        """The answer a requester would accept, or None without any answer."""

        ids = ("meta", "tree", *documents)
        request = SyncRequest(space, uuid4().hex, "node-b", author, tuple((item, b"\0") for item in ids), 1 << 20)
        frames = self.wire.ask(KEYS.orgfs3_sync(space, "node-a"), encode_request(request))
        assert len(frames) <= 1
        return decode_reply(
            frames[0], space_id=space, round=request.round, supplier="node-a", requested=frozenset(ids),
        ) if frames else None

    def chunk(self, space: str, digest: str, author: str = BOB) -> bytes | str | None:
        """The bytes of a block, the code of a refusal, or None without any answer."""

        frames = self.wire.ask(KEYS.orgfs_blob(digest), encode_blob_request(
            space, digest, requester_node="node-b", requester_author=author,
        ))
        assert len(frames) <= 1
        if not frames:
            return None
        value = json.loads(frames[0])
        if value["type"] == "orgfs-error":
            return str(value["code"])
        assert decode_chunk(frames[0])["digest"] == digest
        return base64.b64decode(value["data"])

    def codes(self, space: str, digest: str, author: str = BOB) -> tuple[str | None, str | None]:
        """What the sync query and the block query answer: a refusal code, or ``served``."""

        pulled, block = self.pull(space, author), self.chunk(space, digest, author)
        return (
            None if pulled is None else pulled.code if isinstance(pulled, SyncFailure) else "served",
            "served" if isinstance(block, bytes) else block,
        )

    def close(self) -> None:
        self.wire.refuse = lambda _key: False
        self.node.close()


class Held:
    """Keeps calls of one method inside it until ``release``."""

    def __init__(self) -> None:
        self.entered = threading.Semaphore(0)
        self.open = threading.Event()

    def wrap(self, call: Callable[..., Any]) -> Callable[..., Any]:
        def held(*args: Any, **kwargs: Any) -> Any:
            self.entered.release()
            assert self.open.wait(WAIT)
            return call(*args, **kwargs)

        return held

    def wait_entered(self, count: int = 1) -> None:
        for _ in range(count):
            assert self.entered.acquire(timeout=WAIT)


@contextmanager
def background(*calls: Callable[[], Any]) -> Iterator[list[Any]]:
    """Run calls in threads; their results are complete after the block."""

    results: list[Any] = [None] * len(calls)

    def run(index: int, call: Callable[[], Any]) -> None:
        try:
            results[index] = call()
        except BaseException as error:  # noqa: BLE001 - the test looks at it
            results[index] = error

    threads = [threading.Thread(target=run, args=item, daemon=True) for item in enumerate(calls)]
    for thread in threads:
        thread.start()
    yield results
    for thread in threads:
        thread.join(WAIT)
        assert not thread.is_alive()


__all__ = ["BOB", "EVE", "KEYS", "Held", "Serving", "Wire", "background", "wait_until"]
