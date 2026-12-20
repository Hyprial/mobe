# Write lock and admission (#1546, design gui-polls-and-write-locks §B.4):
# - One RLock per conversation id replaces the process-wide lock. The table
#   counts a writer (refs) under the table lock before it blocks on the
#   conversation lock, drops the count on every exit (exception or
#   cancellation included) and deletes the entry only at zero, so two
#   conversations never share a lock and an entry is never deleted while
#   anyone holds or waits on it.
# - A thread holds one conversation lock at a time. Under pytest, taking a
#   second, different conversation lock raises AssertionError. A nested
#   update_blocks on the same conversation re-enters without a second
#   admission slot.
# - Root membership is checked at commit time. While a change callback runs,
#   every read_blocks of another conversation in the write space records
#   that document's version from the same read (None when it is absent); the
#   write carries them as write_text guards, checked on the space actor in
#   the commit's lock hold. A mismatch is stale-write and the retry re-reads.
#   Reads in other spaces are not guarded: remote copies converge by CRDT.
#   The guarded root document also takes the root's own messages, so a guard
#   failure (reason "guard") means another writer committed: it is retried at
#   once, re-checking, for as long as the ADMISSION_DEADLINE_SECONDS budget
#   lasts, apart from the single retry kept for a stale write of the
#   conversation's own document.
# - Admission: at most ADMISSION_LIMIT update_blocks run at once. Waiting for
#   the conversation lock or for an admission slot has no deadline, as the
#   old global lock had none (a slow burst queues, it does not fail); the slot
#   wait polls in _SLOT_POLL_SECONDS slices and ends with unavailable once the
#   facade reports _effect_closed. Only resource-exhausted retries are
#   budgeted: at most len(RETRY_DELAYS_SECONDS) retries (plus up to half again
#   of jitter) within ADMISSION_DEADLINE_SECONDS of holding the slot, stopped
#   at once on _effect_closed; after the budget the last resource-exhausted is
#   raised unchanged.
"""One OrgFS content CRDT per conversation, shared by direct and group writes.

Values are individually serialized so a concurrent change to a different
block survives. Only read-back of the exact stored payload can release a
delivery body. Independent mutations use independent keys in the same map.
"""

from __future__ import annotations

import json
import os
import random
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from typing import Any

from mobe.core.domain.messaging.conversations.record.contracts import (
    RecordEntry,
    RecordRef,
    RecordUnavailable,
)
from mobe.core.domain.messaging.conversations.record.kinds import parse_block_overlays
from mobe.core.domain.messaging.conversations.record.owner import OWNER_HISTORY_SOURCE
from mobe.core.runtime.ports import StorageError
from mobe.kernel import is_agent_id_segment, parse_user_uri

ROOT = "conversations"
SUFFIX = ".blocks"
ENTRY_MAX_BYTES = 3 * 1024 * 1024
READ_CACHE_FILES = 8
ADMISSION_LIMIT = 16
ADMISSION_DEADLINE_SECONDS = 2.0
RETRY_DELAYS_SECONDS = (0.02, 0.04, 0.08, 0.16)
_CLOSE_POLL_SECONDS = 0.01
_SLOT_POLL_SECONDS = 0.05
type BlockMap = dict[str, str]


class _ConversationLock:
    __slots__ = ("lock", "refs")

    def __init__(self) -> None:
        self.lock = _new_lock()
        self.refs = 0


class _GuardScope:
    __slots__ = ("path", "space", "versions")

    def __init__(self, space: str, path: str) -> None:
        self.space = space
        self.path = path
        self.versions: dict[str, Any] = {}


_new_lock: Callable[[], Any] = threading.RLock
_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[str, _ConversationLock] = {}
_ADMISSION = threading.BoundedSemaphore(ADMISSION_LIMIT)
_LOCAL = threading.local()


def _held() -> list[str]:
    held = getattr(_LOCAL, "held", None)
    if held is None:
        held = _LOCAL.held = []
    return held


def _scopes() -> list[_GuardScope]:
    scopes = getattr(_LOCAL, "scopes", None)
    if scopes is None:
        scopes = _LOCAL.scopes = []
    return scopes


@contextmanager
def _conversation_lock(conversation_id: str) -> Iterator[None]:
    held = _held()
    if held and "PYTEST_CURRENT_TEST" in os.environ:
        raise AssertionError(
            f"one conversation lock at a time: holding {held[-1]}, asked for {conversation_id}"
        )
    with _LOCKS_GUARD:
        entry = _LOCKS.get(conversation_id)
        if entry is None:
            entry = _LOCKS[conversation_id] = _ConversationLock()
        entry.refs += 1
    try:
        entry.lock.acquire()
        try:
            held.append(conversation_id)
            try:
                yield
            finally:
                held.pop()
        finally:
            entry.lock.release()
    finally:
        with _LOCKS_GUARD:
            entry.refs -= 1
            if entry.refs == 0:
                del _LOCKS[conversation_id]


def _record_guard(space: str, path: str, version: Any) -> None:
    scopes = _scopes()
    if scopes and scopes[-1].space == space and scopes[-1].path != path:
        scopes[-1].versions.setdefault(path, version)


def _closed(fs: Any) -> bool:
    return getattr(fs, "_effect_closed", False) is True


def _admit(fs: Any) -> None:
    """Take an admission slot; give up only when the daemon closes."""
    while not _ADMISSION.acquire(timeout=_SLOT_POLL_SECONDS):
        if _closed(fs):
            raise StorageError("unavailable", {"message": "orgfs is closing"})


def _pause(fs: Any, seconds: float) -> bool:
    """Sleep in short steps; False as soon as the daemon closes."""
    until = time.monotonic() + seconds
    while (left := until - time.monotonic()) > 0:
        if _closed(fs):
            return False
        time.sleep(min(left, _CLOSE_POLL_SECONDS))
    return not _closed(fs)


def block_path(conversation_id: str) -> str:
    if not conversation_id or "/" in conversation_id or "\\" in conversation_id:
        raise ValueError("invalid conversation id")
    return f"{ROOT}/{conversation_id}{SUFFIX}"


def decode_blocks(content: str) -> BlockMap:
    try:
        values = json.loads(content)
    except ValueError as error:
        raise RecordUnavailable("invalid-block-document") from error
    if not isinstance(values, dict) or not all(isinstance(v, str) for v in values.values()):
        raise RecordUnavailable("invalid-block-document")
    return values


def read_blocks(fs: Any, space: str, conversation_id: str) -> BlockMap:
    path = block_path(conversation_id)
    try:
        content, version = fs.read_text(space, path)
    except StorageError as error:
        if error.code == "unknown-doc":
            _record_guard(space, path, None)
            return {}
        raise
    _record_guard(space, path, version)
    return decode_blocks(content)


def update_blocks(
    fs: Any, space: str, conversation_id: str, change: Callable[[BlockMap], None],
    *, retry: bool = True, expected_version: str | None = None,
) -> BlockMap:
    """Reapply the change to fresh state on a concurrent document update.

    The callback is a pure snapshot mutation. Callers that need external
    authorization on each attempt use retry=False and retry outside the lock.
    """

    path = block_path(conversation_id)
    if conversation_id in _held():
        deadline = time.monotonic() + ADMISSION_DEADLINE_SECONDS
        return _commit_admitted(fs, space, conversation_id, path, change, retry, expected_version, deadline)
    with _conversation_lock(conversation_id):
        _admit(fs)
        deadline = time.monotonic() + ADMISSION_DEADLINE_SECONDS
        try:
            return _commit_admitted(fs, space, conversation_id, path, change, retry, expected_version, deadline)
        finally:
            _ADMISSION.release()


def _commit_admitted(
    fs: Any, space: str, conversation_id: str, path: str, change: Callable[[BlockMap], None],
    retry: bool, expected_version: str | None, deadline: float,
) -> BlockMap:
    stale_retried = False
    attempts = 0
    while True:
        try:
            return _commit_blocks(fs, space, conversation_id, path, change, expected_version)
        except StorageError as error:
            if error.code == "stale-write" and retry and expected_version is None:
                if error.details.get("reason") == "guard" and time.monotonic() < deadline and not _closed(fs):
                    continue
                if not stale_retried:
                    stale_retried = True
                    continue
            if error.code != "resource-exhausted" or attempts >= len(RETRY_DELAYS_SECONDS):
                raise
            base = RETRY_DELAYS_SECONDS[attempts]
            delay = base + random.uniform(0.0, base / 2)
            attempts += 1
            if time.monotonic() + delay > deadline or not _pause(fs, delay):
                raise


def _commit_blocks(
    fs: Any, space: str, conversation_id: str, path: str, change: Callable[[BlockMap], None],
    expected_version: str | None = None,
) -> BlockMap:
    try:
        snapshot = fs.read_text_snapshot(space, path)
    except StorageError as error:
        if error.code != "unknown-doc":
            raise
        before: BlockMap = {}
        version = None
    else:
        before = decode_blocks(snapshot.content)
        version = snapshot.version
    if expected_version is not None and version != expected_version:
        raise StorageError("stale-write")
    values = before.copy()
    scope = _GuardScope(space, path)
    scopes = _scopes()
    scopes.append(scope)
    try:
        change(values)
    finally:
        scopes.pop()
    if values == before:
        return before
    if version is None:
        try:
            fs.mkdir(space, ROOT)
        except StorageError as error:
            if error.code != "invalid-argument":
                raise
    guards = {"guards": tuple(scope.versions.items())} if scope.versions else {}
    fs.write_text(
        space, path, json.dumps(values, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
        blocks=True, expect_version=version, create_only=version is None, **guards,
    )
    stored = read_blocks(fs, space, conversation_id)
    if any(stored.get(k) != v for k, v in values.items() if before.get(k) != v):
        raise RecordUnavailable("block-read-back-mismatch")
    return stored


def conversation_orgs(placement) -> tuple[set[str], dict[str, str]]:
    """Resolve the current joined organizations and their conversation documents."""
    org_spaces = getattr(placement, "org_spaces", None)
    if not callable(org_spaces):
        raise RecordUnavailable("missing-org-spaces")
    spaces = org_spaces()
    fs = placement.read_fs()
    owners = {}
    for org, ref in spaces.items():
        try:
            docs = fs.listdir(ref.space_id, ROOT, recursive=False)
        except StorageError as error:
            if error.code == "unknown-doc":
                continue
            raise
        for doc in docs:
            if doc.kind == "doc" and doc.name.endswith(SUFFIX):
                cid = doc.name.removesuffix(SUFFIX)
                if cid in owners:
                    raise RecordUnavailable("ambiguous-conversation-org")
                owners[cid] = org
    return set(spaces), owners


def _principal(value: object) -> bool:
    return isinstance(value, str) and (is_agent_id_segment(value) or parse_user_uri(value) is not None)


def _likes(values: BlockMap) -> dict[str, set[str]]:
    by_block: dict[str, set[str]] = {}
    for key, raw in values.items():
        if not key.startswith("reaction:like:"):
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("kind") != "like" or row.get("active") is not True:
            continue
        bid, who = row.get("blockId"), row.get("principal")
        if not isinstance(bid, str) or not bid or bid not in values or not _principal(who):
            continue
        updated = row.get("updatedAtMs")
        if key != f"reaction:like:{bid}:{who}" or type(updated) is not int or updated < 0:
            continue
        by_block.setdefault(bid, set()).add(who)
    return by_block


class _Unpublished(Exception):
    pass


class ConversationReactions:
    """Like a source block without creating a document or replacing its content."""

    def __init__(self, resolve: Callable[[], tuple[Any, str]]) -> None:
        self._resolve = resolve

    def doc_version(self, conversation_id: str) -> str | None:
        fs, space = self._resolve()
        try:
            return str(fs.stat(space, block_path(conversation_id)).version)
        except StorageError as error:
            if error.code == "unknown-doc":
                return None
            raise

    def likes(self, conversation_id: str) -> dict[str, set[str]]:
        fs, space = self._resolve()
        values = read_blocks(fs, space, conversation_id)
        if not values:
            raise RecordUnavailable("missing-published-document")
        return _likes(values)

    def set_like(
        self, conversation_id: str, block_id: str, principal: str, liked: bool, now_ms: int,
        *, expected_version: str,
    ) -> set[str] | None:
        if not _principal(principal):
            raise ValueError("invalid reaction principal")

        def change(values: BlockMap) -> None:
            pub = parse_block_overlays(values).publishes.get(block_id)
            if block_id not in values or not pub or not pub.published:
                raise _Unpublished
            if (principal in _likes(values).get(block_id, ())) == liked:
                return
            values[f"reaction:like:{block_id}:{principal}"] = json.dumps({
                "kind": "like", "blockId": block_id, "principal": principal,
                "active": liked, "updatedAtMs": now_ms,
            }, sort_keys=True, separators=(",", ":"))

        fs, space = self._resolve()
        try:
            stored = update_blocks(fs, space, conversation_id, change, retry=False, expected_version=expected_version)
        except _Unpublished:
            return None
        return _likes(stored).get(block_id, set())


def append_blocks(fs: Any, space: str, conversation_id: str, items: BlockMap) -> BlockMap:
    def insert(values: BlockMap) -> None:
        for key, value in items.items():
            values.setdefault(key, value)

    return update_blocks(fs, space, conversation_id, insert)


def parse_records(content: str) -> dict[str, RecordEntry]:
    """One body per message, retaining the independent delivery source keys."""

    records = {}
    for block_id, value in decode_blocks(content).items():
        entry = RecordEntry.from_line(value)
        if entry is None or entry.message_id != block_id:
            continue
        records[entry.key] = entry
        raw = json.loads(value)
        for source in raw.get("sources", []):
            if not isinstance(source, dict) or set(source) != _SOURCE_FIELDS:
                continue
            copy = RecordEntry.from_line(json.dumps({**raw, **source}))
            if copy is not None:
                records[copy.key] = copy
    return records


_SOURCE_FIELDS = {"source", "position", "key", "recordedAtMs"}


def _record(values: BlockMap, entry: RecordEntry) -> bool:
    """Report new or corrected content, excluding changes to source bookkeeping."""
    value = values.get(entry.message_id)
    if value is None:
        values[entry.message_id] = entry.to_line().rstrip()
        return True
    stored = RecordEntry.from_line(value)
    if (
        stored is not None and stored.source == OWNER_HISTORY_SOURCE
        and entry.source != OWNER_HISTORY_SOURCE and not json.loads(value).get("sources")
        and stored != replace(
            entry, key=stored.key, source=stored.source, position=stored.position, recorded_at_ms=stored.recorded_at_ms,
        )
    ):
        values[entry.message_id] = entry.to_line().rstrip()
        return True
    if stored is None or (stored.sender, stored.recipient, stored.cell_id) != (
        entry.sender, entry.recipient, entry.cell_id
    ):
        raise RecordUnavailable("conflicting-block")
    if stored.key == entry.key or stored.body != entry.body or stored.payload_sha256 != entry.payload_sha256:
        return False
    raw = json.loads(value)
    sources = raw.setdefault("sources", [])
    if all(source["key"] != entry.key for source in sources):
        sources.append({k: v for k, v in entry.to_json().items() if k in _SOURCE_FIELDS})
        values[entry.message_id] = json.dumps(raw, sort_keys=True, separators=(",", ":"))
    return False


class BlockStore:
    """Direct conversation writer and body reference resolver."""

    def __init__(
        self, *, fs: Callable[[], Any], space_for: Callable[[str], str | None],
        on_commit: Callable[[str], None] | None = None,
    ) -> None:
        self._fs = fs
        self._space_for = space_for
        self._on_commit = on_commit
        self._lock = threading.Lock()
        self._cache: OrderedDict[tuple[str, str], tuple[str, dict[str, RecordEntry]]] = OrderedDict()

    def append(
        self, authority: str, cell_id: str, entries: Sequence[RecordEntry],
        *, only_missing: bool = False,
    ) -> dict[str, tuple[RecordRef, RecordEntry]]:
        try:
            fs, space = self._fs(), self._space_for(authority)
            if not space:
                raise RecordUnavailable("no-owner-home-space")

            added = False

            def record(values: BlockMap) -> None:
                nonlocal added
                added = False
                for entry in entries:
                    if entry.cell_id != cell_id:
                        raise ValueError("wrong conversation")
                    if only_missing and entry.message_id in values:
                        continue
                    if _record(values, entry):
                        added = True

            stored = update_blocks(fs, space, cell_id, record)
            result = {}
            for entry in entries:
                block = RecordEntry.from_line(stored[entry.message_id])
                if block is None or block.cell_id != cell_id or block.message_id != entry.message_id:
                    raise RecordUnavailable("invalid-message-block")
                result[entry.key] = (RecordRef(space, block_path(cell_id), block.key), block)
            if added and self._on_commit is not None:
                self._on_commit(cell_id)
            return result
        except (OSError, StorageError, ValueError, KeyError) as error:
            raise RecordUnavailable(str(getattr(error, "code", type(error).__name__))) from error

    def read(self, ref: RecordRef) -> RecordEntry | None:
        if not ref.path.endswith(SUFFIX):
            return None
        try:
            fs = self._fs()
            version = str(fs.stat(ref.space_id, ref.path).version)
            key = (ref.space_id, ref.path)
            with self._lock:
                cached = self._cache.get(key)
            if cached is not None and cached[0] == version:
                return cached[1].get(ref.key)
            content, read_version = fs.read_text(ref.space_id, ref.path)
            entries = parse_records(content)
            with self._lock:
                self._cache[key] = (str(read_version), entries)
                self._cache.move_to_end(key)
                while len(self._cache) > READ_CACHE_FILES:
                    self._cache.popitem(last=False)
            return entries.get(ref.key)
        except (OSError, StorageError, RecordUnavailable):
            return None
