# Read positions (#1838):
# - One overwritten entry per conversation let the lower of two concurrent positions win. Each position is
#   now an entry of its own, named by the position, and a writer removes only lower ones. Whatever two
#   devices do at once, the furthest entry survives the merge, and usually one entry is left.
# - ``read_through`` is still written, because v0.5.6.2 reads only that entry, and still read, because
#   v0.5.6.2 writes only that one. Among v0.5.6.2 devices it can still move back.
# - #3232: A visible feed item can be ahead of an unseen post. Record such reads separately until
#   a continuous position covers them. A chat read still advances through the specified message.
"""Private saves, continuous read positions and individual feed reads in the viewer's home."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from mobe.core.domain.messaging.conversations.record import after_save
from mobe.core.runtime.ports import StorageError

_PATH = "personal/block-state.blocks"
_POSITION = "read_position:"
_EXACT = "feed_read:"
_LOCK = threading.RLock()
type Position = tuple[int, str]
type ReadItems = list[tuple[str, str, int]]
type FeedSelection = tuple[ReadItems, dict[str, dict[str, int]], set[tuple[str, str]]]


def _encode(values: dict | list) -> str:
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _decode(raw: str) -> dict:
    try:
        values = json.loads(raw)
    except ValueError as error:
        raise StorageError("invalid-personal-state") from error
    if not isinstance(values, dict):
        raise StorageError("invalid-personal-state")
    return values


def _position_key(viewer: str, cid: str, position: Position) -> str:
    return _POSITION + _encode([viewer, cid, *position])


def _positions(viewer: str, values: dict[str, str], prefix: str) -> dict[str, list[Position]]:
    """The viewer's position entries by conversation."""

    found: dict[str, list[Position]] = {}
    for key in values:
        if not key.startswith(prefix):
            continue
        try:
            entry = json.loads(key.removeprefix(prefix))
            owner, cid, at, bid = entry
        except (TypeError, ValueError) as error:
            raise StorageError("invalid-conversation-watermark") from error
        if type(at) is not int or not isinstance(bid, str) or not bid:
            raise StorageError("invalid-conversation-watermark")
        if not isinstance(entry, list) or not all(isinstance(v, str) and v for v in (owner, cid)):
            raise StorageError("invalid-conversation-watermark")
        if prefix == _EXACT and values[key] != "1":
            raise StorageError("invalid-personal-state")
        if owner == viewer:
            found.setdefault(cid, []).append((at, bid))
    return found


@dataclass(frozen=True, slots=True)
class ViewerState:
    viewer: str
    _values: dict[str, str]
    _marks: dict[str, list[Position]] = field(init=False, repr=False, compare=False)
    _seen: dict[str, set[Position]] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_marks", _positions(self.viewer, self._values, _POSITION))
        seen = _positions(self.viewer, self._values, _EXACT)
        object.__setattr__(self, "_seen", {cid: set(rows) for cid, rows in seen.items()})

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
        marks = self._marks.get(cid, [])
        row = self._row(f"read_through:{self.viewer}:{cid}")
        if not row:
            return max(marks, default=(-1, ""))
        at, bid = row.get("throughAtMs"), row.get("throughMessageId")
        if type(at) is not int or not isinstance(bid, str) or not bid:
            raise StorageError("invalid-conversation-watermark")
        return max([(at, bid), *marks])

    def unread(self, cid: str, bid: str, at: int) -> bool:
        return (at, bid) > self.read_through(cid) and (at, bid) not in self._seen.get(cid, ())

    def _advance(self, cid: str, position: Position) -> dict[str, str | None]:
        at, bid = position
        changes: dict[str, str | None] = {
            _position_key(self.viewer, cid, lower): None for lower in self._marks.get(cid, []) if lower < position
        }
        for seen in self._seen.get(cid, ()):
            if seen <= position:
                changes[_EXACT + _encode([self.viewer, cid, *seen])] = None
        changes[_position_key(self.viewer, cid, position)] = "1"
        changes[f"read_through:{self.viewer}:{cid}"] = _encode({"throughAtMs": at, "throughMessageId": bid})
        return changes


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
        self, viewer: str, change: Callable[[ViewerState], dict[str, str | None]],
    ) -> ViewerState:
        """Write the entries *change* returns; ``None`` removes one."""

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
                            raise StorageError("unavailable") from error
                values = {k: v for k, v in (before._values | changes).items() if v is not None}
                try:
                    fs.write_text(
                        space, _PATH, _encode(values), blocks=True,
                        expect_version=version, create_only=version is None,
                    )
                except StorageError as error:
                    if error.code == "stale-write" and attempt < 2:
                        continue
                    raise
                with after_save():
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

        def change(state: ViewerState) -> dict[str, str | None]:
            authorize()
            previous = state._row(key)
            if previous.get("active") is saved or previous.get("updatedAtMs", 0) > now_ms:
                return {}
            return {key: _encode({"active": saved, "updatedAtMs": now_ms})}

        state = self._update(viewer, change)
        with after_save():
            return state.saved(cid, bid)

    def mark_read(
        self, viewer: str, eligible: Callable[[], ReadItems],
    ) -> list[tuple[str, str]]:
        """Report every requested unread item against the same pre-write position."""
        cleared: list[tuple[str, str]] = []

        def change(state: ViewerState) -> dict[str, str | None]:
            cleared.clear()
            latest: dict[str, Position] = {}
            for cid, bid, at in eligible():
                if (at, bid) > state.read_through(cid):
                    cleared.append((cid, bid))
                    latest[cid] = max(latest.get(cid, (-1, "")), (at, bid))
            changes: dict[str, str | None] = {}
            for cid, position in latest.items():
                changes.update(state._advance(cid, position))
            return changes

        self._update(viewer, change)
        return cleared

    def mark_feed_read(
        self, viewer: str, eligible: Callable[[], FeedSelection],
    ) -> list[tuple[str, str]]:
        """Leave unrequested posts unread. Related events keep their read-through ordering."""
        cleared: list[tuple[str, str]] = []

        def change(state: ViewerState) -> dict[str, str | None]:
            cleared.clear()
            requested, visible, related = eligible()
            selected: dict[str, set[Position]] = {}
            for cid, bid, at in requested:
                if state.unread(cid, bid, at):
                    cleared.append((cid, bid))
                    selected.setdefault(cid, set()).add((at, bid))
            changes: dict[str, str | None] = {}
            for cid, targets in selected.items():
                positions = {(at, bid) for bid, at in visible[cid].items()}
                events = {pos for pos in positions if (cid, pos[1]) in related}
                if marked := targets & events:
                    through = max(marked)
                    targets.update(pos for pos in events if pos <= through)
                previous = state.read_through(cid)
                seen = state._seen.get(cid, set())
                pending = {pos for pos in positions if pos > previous}
                gaps = pending - targets - seen
                first_gap = min(gaps) if gaps else None
                through = max((pos for pos in pending if first_gap is None or pos < first_gap), default=previous)
                if through > previous:
                    changes.update(state._advance(cid, through))
                for pos in targets - seen:
                    if pos > through:
                        changes[_EXACT + _encode([viewer, cid, *pos])] = "1"
            return changes

        self._update(viewer, change)
        return cleared
