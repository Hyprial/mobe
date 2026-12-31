"""Exact feed exposure markers keep an unseen neighbour unread without a native actor."""

from __future__ import annotations

from types import SimpleNamespace

from mobe.core.domain.messaging.feed.personal import PersonalState


class MemoryFs:
    def __init__(self) -> None:
        self._content: dict[str, str] = {}
        self._version = 0

    def read_text_snapshot(self, _space: str, path: str):
        if path not in self._content:
            from mobe.core.runtime.ports import StorageError
            raise StorageError("unknown-doc")
        return SimpleNamespace(content=self._content[path], version=self._version)

    def read_text(self, _space: str, path: str):
        if path not in self._content:
            from mobe.core.runtime.ports import StorageError
            raise StorageError("unknown-doc")
        return self._content[path], self._version

    def mkdir(self, _space: str, _path: str) -> None:
        return None

    def write_text(self, _space: str, path: str, content: str, **_kwargs) -> None:
        self._content[path] = content
        self._version += 1


def test_marking_newer_feed_post_does_not_consume_older_post() -> None:
    fs = MemoryFs()
    state = PersonalState(lambda: (fs, "space"))
    cid = "g.room"
    cleared = state.mark_feed_read(
        "user:alice",
        lambda: (
            [(cid, "new", 200)],
            {cid: {"old": 100, "new": 200}},
            set(),
        ),
    )

    assert cleared == [(cid, "new")]
    stored = state.read("user:alice")
    assert stored.unread(cid, "old", 100)
    assert not stored.unread(cid, "new", 200)
