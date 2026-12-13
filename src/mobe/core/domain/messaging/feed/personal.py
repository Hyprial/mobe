"""Private saves and one conversation read position per viewer in the owner home."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mobe.core.runtime.ports import StorageError

_PATH = "personal/block-state.blocks"
_LOCK = threading.RLock()
type Position = tuple[int, str]
type ReadItems = list[tuple[str, str, int]]


def _encode(values: dict) -> str:
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _decode(raw: str) -> dict:
    try:
        values = json.loads(raw)
    except ValueError as error:
        raise StorageError("invalid-personal-state") from error
    if not isinstance(values, dict):
        raise StorageError("invalid-personal-state")
    return values


@dataclass(frozen=True, slots=True)
class ViewerState:
    viewer: str
    _values: dict[str, str]

    def _row(self, key: str) -> dict:
        raw = self._values.get(key)
        if raw is None:
            return {}
        if not isinstance(raw, str):
            raise StorageError("invalid-personal-state")
        return _decode(raw)

    def saved(self, cid: str, bid: str) -> bool:
        return self._row(f"save:{self.viewer}:{cid}:{bid}").get("active") is True

    def read_through(self, cid: str) -> Position:
        row = self._row(f"read_through:{self.viewer}:{cid}")
        if not row:
            return (-1, "")
        at, bid = row.get("throughAtMs"), row.get("throughMessageId")
        if type(at) is not int or not isinstance(bid, str) or not bid:
            raise StorageError("invalid-conversation-watermark")
        return at, bid

    def unread(self, cid: str, bid: str, at: int) -> bool:
        return (at, bid) > self.read_through(cid)


class PersonalState:
    def __init__(self, resolve: Callable[[], tuple[Any, str]]) -> None:
        self._resolve = resolve

    def read(self, viewer: str) -> ViewerState:
        fs, space = self._resolve()
        try:
            content, _ = fs.read_text(space, _PATH)
        except StorageError as error:
            if error.code != "unknown-doc":
                raise
            return ViewerState(viewer, {})
        return ViewerState(viewer, _decode(content))

    def _update(
        self, viewer: str, change: Callable[[ViewerState], dict[str, str]],
    ) -> ViewerState:
        with _LOCK:
            for attempt in range(3):
                fs, space = self._resolve()
                try:
                    snapshot = fs.read_text_snapshot(space, _PATH)
                except StorageError as error:
                    if error.code != "unknown-doc":
                        raise
                    before = ViewerState(viewer, {})
                    version = None
                else:
                    before = ViewerState(viewer, _decode(snapshot.content))
                    version = snapshot.version
                changes = change(before)
                if not changes:
                    return before
                if version is None:
                    try:
                        fs.mkdir(space, "personal")
                    except StorageError as error:
                        if error.code != "invalid-argument":
                            raise
                try:
                    fs.write_text(
                        space, _PATH, _encode(before._values | changes), blocks=True,
                        expect_version=version, create_only=version is None,
                    )
                except StorageError as error:
                    if error.code == "stale-write" and attempt < 2:
                        continue
                    raise
                content, _ = fs.read_text(space, _PATH)
                stored = _decode(content)
                if any(stored.get(k) != v for k, v in changes.items()):
                    raise StorageError("personal-state-read-back-mismatch")
                return ViewerState(viewer, stored)
        raise StorageError("stale-write")

    def set_saved(
        self, viewer: str, cid: str, bid: str, saved: bool, now_ms: int,
        *, authorize: Callable[[], None],
    ) -> bool:
        key = f"save:{viewer}:{cid}:{bid}"

        def change(state: ViewerState) -> dict[str, str]:
            authorize()
            previous = state._row(key)
            if previous.get("active") is saved or previous.get("updatedAtMs", 0) > now_ms:
                return {}
            return {key: _encode({"active": saved, "updatedAtMs": now_ms})}

        return self._update(viewer, change).saved(cid, bid)

    def mark_read(
        self, viewer: str, eligible: Callable[[], ReadItems],
    ) -> list[tuple[str, str]]:
        """Report every requested unread item against the same pre-write position."""
        cleared: list[tuple[str, str]] = []

        def change(state: ViewerState) -> dict[str, str]:
            cleared.clear()
            latest: dict[str, Position] = {}
            for cid, bid, at in eligible():
                if state.unread(cid, bid, at):
                    cleared.append((cid, bid))
                    latest[cid] = max(latest.get(cid, (-1, "")), (at, bid))
            return {
                f"read_through:{viewer}:{cid}": _encode({"throughAtMs": at, "throughMessageId": bid})
                for cid, (at, bid) in latest.items()
            }

        self._update(viewer, change)
        return cleared
