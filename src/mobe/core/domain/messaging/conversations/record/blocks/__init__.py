# Write lock and admission (#1546, design gui-polls-and-write-locks §B.4):
# - One RLock per conversation id replaces the process-wide lock. The table
#   counts a writer (refs) under the table lock before it blocks on the
#   conversation lock, drops the count on every exit (exception or
#   cancellation included) and deletes the entry only at zero, so two
#   conversations never share a lock and an entry is never deleted while
#   anyone holds or waits on it.
# - A write holds at most two conversation locks: the conversation and, for
#   a child conversation, its own root, taken together in id order. The
#   child -> root association is immutable; the group log registers it
#   (bind_root) when it resolves or creates the link, and the per-process
#   table keeps it. A write of a child with a known root takes both locks up
#   front. If a change callback reads the registered root without holding
#   it, the attempt aborts with the module-private _RelockForRoot (a
#   BaseException, so callers' "except Exception" cannot swallow it; it never
#   escapes update_blocks) before the read and nothing is written, and
#   update_blocks re-runs the pure callback holding both locks; this happens
#   at most once per child per process. Reading any other conversation inside
#   a change callback is a bug and raises AssertionError (the group log lets
#   AssertionError through its broad "unavailable" handlers). A registration
#   is kept even when the link later fails validation: the link names one
#   fixed root, a conflicting link raises, and a child id is minted from its
#   root id, so a kept entry can never point a child at a wrong root. Taking a further
#   lock while holding one (a nested update_blocks of another conversation)
#   raises AssertionError under pytest. A nested update_blocks on a held
#   conversation re-enters without a second admission slot.
# - Local root writers are excluded by the root lock. Root changes that take
#   no local lock (remote updates applied by the space) are caught at commit
#   time: while a change callback runs, every read_blocks of the root in the
#   write space records that document's version from the same read (None when
#   absent); the write carries them as write_text guards, checked on the
#   space actor in the commit's lock hold. A guard mismatch (reason "guard")
#   is re-checked at once for as long as the ADMISSION_DEADLINE_SECONDS budget
#   lasts, apart from the single retry kept for a stale write of the
#   conversation's own document. Reads in other spaces are not guarded:
#   remote copies converge by CRDT. A narrower guard on the folded
#   membership would need the group fold on the space actor (domain logic in
#   the storage layer), so the guard stays the document version.
# - Admission: at most ADMISSION_LIMIT update_blocks run at once. Waiting for
#   a conversation lock or for an admission slot has no deadline, as the old
#   global lock had none (a slow burst queues, it does not fail); both waits
#   poll in _SLOT_POLL_SECONDS slices and end with unavailable once the facade
#   reports _effect_closed. Only resource-exhausted retries are
#   budgeted: at most len(RETRY_DELAYS_SECONDS) retries (plus up to half again
#   of jitter) within ADMISSION_DEADLINE_SECONDS of holding the slot, stopped
#   at once on _effect_closed; after the budget the last resource-exhausted is
#   raised unchanged.
# Stored-value reply (#1550 G3, design §B.5 item 6): when the store has the
# port capability ``StoredWrites`` and says it is available, the reply carries the text the space actor
# rebuilt from the durable store after the commit, so the caller checks its
# written keys against that text and skips its own read round trip.  A reply
# without text, or a store without the capability (test fakes, wrappers,
# overridden ``write_text``), falls back to the real durable read through
# ``read_blocks``; only exactly stored content ever passes the read-back
# check.  A mismatch or a failed read answers ``commitState=saved``: the write
# was confirmed before it was read back (design §B.5.1, row 9).  A failed
# reply for the parent directory says nothing about the document, which was
# not written yet, so that is an ordinary failure.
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
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from typing import Any

from mobe.core.domain.messaging.conversations.record.contracts import (
    RecordEntry,
    RecordRef,
    RecordUnavailable,
    after_save,
    record_failure,
    unknown_commit_state,
)
from mobe.core.domain.messaging.conversations.record.kinds import parse_block_overlays
from mobe.core.domain.messaging.conversations.record.owner import OWNER_HISTORY_SOURCE
from mobe.core.runtime.ports import StorageError, StoredWrites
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
    __slots__ = ("conversation_id", "path", "space", "versions")

    def __init__(self, space: str, conversation_id: str, path: str) -> None:
        self.space = space
        self.conversation_id = conversation_id
        self.path = path
        self.versions: dict[str, Any] = {}


class _RelockForRoot(BaseException):
    """A change callback reached its child's root without holding it."""


_new_lock: Callable[[], Any] = threading.RLock
_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[str, _ConversationLock] = {}
_ADMISSION = threading.BoundedSemaphore(ADMISSION_LIMIT)
_LOCAL = threading.local()
_ROOTS_GUARD = threading.Lock()
_ROOTS: dict[str, str] = {}


def bind_root(child_id: str, root_id: str) -> None:
    """Register a child's immutable root; a different root is a conflict."""
    if child_id == root_id:
        raise ValueError("a conversation is not its own root")
    with _ROOTS_GUARD:
        if _ROOTS.setdefault(child_id, root_id) != root_id:
            raise RecordUnavailable("conflicting-group-association")


def _root_of(conversation_id: str) -> str | None:
    with _ROOTS_GUARD:
        return _ROOTS.get(conversation_id)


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
def _conversation_locks(fs: Any, conversation_ids: Sequence[str]) -> Iterator[None]:
    held = _held()
    if held and "PYTEST_CURRENT_TEST" in os.environ:
        raise AssertionError(
            f"one conversation write at a time: holding {held[-1]}, asked for {conversation_ids[0]}"
        )
    with ExitStack() as stack:
        for conversation_id in sorted(conversation_ids):
            stack.enter_context(_conversation_lock(fs, conversation_id))
        yield


@contextmanager
def _conversation_lock(fs: Any, conversation_id: str) -> Iterator[None]:
    held = _held()
    with _LOCKS_GUARD:
        entry = _LOCKS.get(conversation_id)
        if entry is None:
            entry = _LOCKS[conversation_id] = _ConversationLock()
        entry.refs += 1
    try:
        while not entry.lock.acquire(timeout=_SLOT_POLL_SECONDS):
            if _closed(fs):
                raise StorageError("unavailable", {"message": "orgfs is closing"})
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


def _check_read(conversation_id: str) -> None:
    scopes = _scopes()
    if not scopes or scopes[-1].conversation_id == conversation_id or conversation_id in _held():
        return
    writing = scopes[-1].conversation_id
    if _root_of(writing) == conversation_id:
        raise _RelockForRoot
    raise AssertionError(f"a change of {writing} read {conversation_id}, which is not its root")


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
    except (ValueError, RecursionError) as error:
        raise RecordUnavailable("invalid-block-document") from error
    if not isinstance(values, dict) or not all(isinstance(v, str) for v in values.values()):
        raise RecordUnavailable("invalid-block-document")
    return values


def read_blocks(fs: Any, space: str, conversation_id: str) -> BlockMap:
    path = block_path(conversation_id)
    _check_read(conversation_id)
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
    root = _root_of(conversation_id)
    while True:
        try:
            with _conversation_locks(fs, (conversation_id,) if root is None else (conversation_id, root)):
                _admit(fs)
                deadline = time.monotonic() + ADMISSION_DEADLINE_SECONDS
                try:
                    return _commit_admitted(
                        fs, space, conversation_id, path, change, retry, expected_version, deadline,
                    )
                finally:
                    _ADMISSION.release()
        except _RelockForRoot:
            if root is not None:
                raise AssertionError(f"{conversation_id} reached its root while holding it") from None
            root = _root_of(conversation_id)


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
    scope = _GuardScope(space, conversation_id, path)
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
            if unknown_commit_state(error) is not None:
                raise StorageError("unavailable") from error
            if error.code != "invalid-argument":
                raise
    guards = {"guards": tuple(scope.versions.items())} if scope.versions else {}
    body = json.dumps(values, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    options = {"blocks": True, "expect_version": version, "create_only": version is None, **guards}
    if isinstance(fs, StoredWrites) and fs.stored_writes_available():
        text = fs.write_text_stored(space, path, body, **options).text
    else:
        fs.write_text(space, path, body, **options)
        text = None
    with after_save():
        stored = read_blocks(fs, space, conversation_id) if text is None else decode_blocks(text)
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
        except (ValueError, RecursionError):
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
        try:
            raw = json.loads(value)
        except (ValueError, RecursionError):
            continue
        entry = RecordEntry.from_json(raw)
        if entry is None or entry.message_id != block_id:
            continue
        records[entry.key] = entry
        for source in raw.get("sources", []):
            if not isinstance(source, dict) or set(source) != _SOURCE_FIELDS:
                continue
            copy = RecordEntry.from_json({**raw, **source})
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
    try:
        raw = json.loads(value)
    except (ValueError, RecursionError) as error:
        raise RecordUnavailable("conflicting-block") from error
    stored = RecordEntry.from_json(raw)
    if (
        stored is not None and stored.source == OWNER_HISTORY_SOURCE
        and entry.source != OWNER_HISTORY_SOURCE and not raw.get("sources")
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
    sources = raw.setdefault("sources", [])
    if all(source["key"] != entry.key for source in sources):
        sources.append({k: v for k, v in entry.to_json().items() if k in _SOURCE_FIELDS})
        try:
            values[entry.message_id] = json.dumps(raw, sort_keys=True, separators=(",", ":"))
        except (ValueError, RecursionError) as error:
            raise RecordUnavailable("conflicting-block") from error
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
            with after_save():
                for entry in entries:
                    block = RecordEntry.from_line(stored[entry.message_id])
                    if block is None or block.cell_id != cell_id or block.message_id != entry.message_id:
                        raise RecordUnavailable("invalid-message-block")
                    result[entry.key] = (RecordRef(space, block_path(cell_id), block.key), block)
                if added and self._on_commit is not None:
                    self._on_commit(cell_id)
            return result
        except (OSError, StorageError, ValueError, KeyError) as error:
            raise record_failure(error) from error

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
