# Decision record (C3, 2026-11-25, design §4.3 blob fallback):
# - The blob plane is reused unchanged: key orgfs_blob(digest), the chunk
#   codecs and BlobStore from storage/blobs.py.  The journal mesh's
#   fetch_blob (network/sync.py) and its handler (network/queries.py) are
#   methods bound to OrgFsMesh state (store, replica, member gate), so they are
#   re-expressed here against the same codecs instead of imported; the
#   chunk loop, the "absence answers never decide" rule and the final sha256
#   check through blobs.assemble are kept as they were.
# - request_blob / fetch_blob (§4.7 revision) follow OrgFsMesh.request_blob
#   (network/recovery.py) and MeshSync.fetch_blob (network/sync.py): one
#   coalesced worker job per digest whose waiters share one Event, at most 32
#   waiting digests (overflow sets the Event at once and logs
#   orgfs.content.blob-fetch-dropped), candidates from holder_discovery and
#   peers seen, each gated by presence and SyncHost.supplier_allowed, fetched
#   bytes pinned under "replica".  The Event means "this attempt ended", not
#   "the blob arrived".  fetch_blob raises SyncError where the mesh raised
#   StoreError; the phase D caller (composition/content.py) must catch it.
# - A temporary sync blob is pinned under reason "sync" and remembered with
#   its expiry.  Expiry calls BlobStore.unpin(space, digest, "sync") (phase D
#   P0; C3 report §4-8), which drops only that reason, so a digest the space
#   also holds for another reason keeps those rows; the bytes are deleted only
#   when no space references the digest any more.
# - The node's blob handler (``composition/node_queries``) finds the space
#   named in the request; ``serve_blob`` answers for that space only.
# - Package F6 (real-node finding R3-1): every blob request names its
#   requester (node and author, the same self-reported source as the sync
#   request) and the handler applies the pull rule to the author: a requester
#   that is not a current member, removed or never invited, gets
#   ``not-a-member`` and no chunk.  That code is not an absence answer, so it
#   decides the fetch.  A node that is not a current member itself requests
#   no blob: request_blob ends at once and fetch_blob raises ``not-a-member``
#   with reason ``local-not-member``.
# - #2144: a chunk whose query this node's own session replacement cut is asked
#   again at the same offset within the time of that chunk (``_attempts``).
"""Temporary sync blobs: serve chunks, fetch and verify, expire."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import Future
from contextlib import AbstractContextManager, suppress
import json
from threading import Event
import time
from typing import TYPE_CHECKING, Any

from mobe.core.edge.adapters.storage.replicated_spaces.storage.blobs import (
    ORGFS_BLOB_CHUNK_BYTES,
    BlobError,
    BlobMissing,
    assemble,
    decode_chunk,
    encode_request,
)
from mobe.core.edge.adapters.storage.replicated_spaces.sync.interface import (
    SYNC_BLOB_FETCH_QUEUE_LIMIT,
    SYNC_BLOB_FETCH_TIMEOUT_SECONDS,
    SYNC_BLOB_REASON,
    SYNC_BLOB_TTL_SECONDS,
    SYNC_FETCHED_BLOB_REASON,
    QueryRefused,
    SyncError,
)

if TYPE_CHECKING:
    from mobe.core.edge.adapters.storage.replicated_spaces.storage.blobs import BlobStore
    from mobe.core.runtime.ports.interface import KeySpace, TransportSession

_ABSENCE_CODES = frozenset({"unknown-blob", "unknown-space"})


def _parse(payload: bytes) -> dict[str, Any]:
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


class SyncBlobMixin:
    """Blob responsibilities of the sole StateSpaceSync state host."""

    session: TransportSession
    _keys: KeySpace
    space_id: str
    node_id: str
    blob_store: BlobStore | None
    _attempts: Callable[[float, float], Iterator[float]]
    _serving: Callable[[], AbstractContextManager[None]]
    _query_place: Callable[[], AbstractContextManager[None]]

    def serve_blob(self, request: Mapping[str, Any]) -> bytes:
        """The chunk frame for one decoded request, or ``QueryRefused``."""

        with self._serving():
            author = request["requester"]["author"]
            self._refuse_removed_device(request["requester"]["node"])
            if not self.host.requester_allowed(author):
                reason = "requester-removed" if self.host.requester_removed(author) else "requester-not-member"
                raise QueryRefused("not-a-member", "requester is not a current member", reason=reason)
            store = self.blob_store
            if store is None:
                raise QueryRefused("unavailable", "blob store is unavailable")
            with self._query_place():
                digest = request["digest"]
                try:
                    chunk = store.get_referenced_chunk(request)
                    if chunk is not None:
                        return chunk
                    found, version = self.host.blob_node_snapshot(digest, allow_cached_hit=True)
                    if found:
                        return store.get_chunk(request)
                    chunk = store.get_referenced_chunk(request)
                    if chunk is not None:
                        return chunk
                except BlobMissing:
                    self.host.blob_node_snapshot(digest)
                    raise
                found, current_version = self.host.blob_node_snapshot(digest)
                if found or current_version is not version:
                    raise QueryRefused("busy", "the space's nodes changed")
                raise QueryRefused("unknown-blob", "the named space does not reference this block")

    def _put_temporary_blob(self, update: bytes) -> str | None:
        store = self.blob_store
        if store is None:
            return None
        with self._temporary_blob_lock:
            digest = store.put(self.space_id, update, reason=SYNC_BLOB_REASON)
            self._temporary_blobs[digest] = time.monotonic() + SYNC_BLOB_TTL_SECONDS
        return digest

    def _expire_temporary_blobs(self, now: float) -> None:
        store = self.blob_store
        if store is None:
            return
        with self._temporary_blob_lock:
            expired = tuple(digest for digest, until in self._temporary_blobs.items() if until <= now)
            if not expired:
                return
            try:
                store.queue_reclaims(self.space_id, expired, SYNC_BLOB_REASON)
            except Exception as exc:
                self._log("warn", "orgfs.sync.blob-expire-failed", count=len(expired), reason=type(exc).__name__)
                return
            for digest in expired:
                del self._temporary_blobs[digest]
        if self._retry_blob_reclaims is not None:
            self._retry_blob_reclaims()

    def fetch_blob(self, holder: str, digest: str, *, size_hint: int | None = None) -> bytes:
        """Fetch one blob through the blob channel and verify its sha256."""

        if not self._local_member():
            raise SyncError("not-a-member", "this node is not a current member of the space",
                            reason="local-not-member")
        if not self._supplier_allowed(holder):
            raise SyncError("not-a-member", "blob supplier is not an online host")
        self._require_member_supplier(holder)
        return self._fetch_blob(digest, size_hint, timeout=SYNC_BLOB_FETCH_TIMEOUT_SECONDS, exact=False)

    def request_blob(self, digest: str) -> Event:
        """Join one bounded, coalesced fetch; the Event is not proof of arrival."""

        completed = Event()
        store = self.blob_store
        if store is None or store.contains(digest) or self._closed or not self._local_member():
            completed.set()
            return completed
        rejected: str | None = None
        future: Future[object] | None = None
        with self._worker_lock:
            if self._closed:
                completed.set()
                return completed
            existing = self._blob_waiters.get(digest)
            if existing:
                return existing[0]
            if len(self._blob_waiters) >= SYNC_BLOB_FETCH_QUEUE_LIMIT:
                rejected = "queue-full"
            else:
                self._blob_waiters[digest] = [completed]
                try:
                    future = self._worker_executor.submit(self._run_blob_request, digest)
                except RuntimeError:
                    self._blob_waiters.pop(digest, None)
                    rejected = "worker-closed"
                else:
                    self._worker_futures.add(future)
        if future is not None:
            future.add_done_callback(self._worker_finished)
        if rejected is not None:
            completed.set()
            self._log("warn", "orgfs.content.blob-fetch-dropped", reason=rejected,
                      digest=digest, queueLimit=SYNC_BLOB_FETCH_QUEUE_LIMIT)
        return completed

    def _run_blob_request(self, digest: str) -> None:
        try:
            for holder in self._candidate_peers():
                if self._closed or not self._local_member():
                    break
                try:
                    if not self.host.supplier_allowed(holder):
                        continue
                    payload = self._fetch_blob(digest, None, timeout=SYNC_BLOB_FETCH_TIMEOUT_SECONDS, exact=False)
                    store = self.blob_store
                    if store is not None and store.put(self.space_id, payload, reason=SYNC_FETCHED_BLOB_REASON) == digest:
                        break
                except Exception as exc:  # noqa: BLE001 - try the next holder
                    self._log("warn", "orgfs.update.blob-fetch-failed", supplier=holder, digest=digest,
                              reason=getattr(exc, "code", type(exc).__name__))
        finally:
            with self._worker_lock:
                waiters = self._blob_waiters.pop(digest, [])
            for waiter in waiters:
                waiter.set()

    def _fetch_blob(
        self, digest: str, size: int | None, *, timeout: float, exact: bool = True, deadline: float | None = None,
    ) -> bytes:
        """Fetch a blob; every chunk has ``timeout``, but a cut query is not repeated after ``deadline``."""

        chunks: list[bytes] = []
        offset = 0
        total = size if exact else None
        started = time.monotonic()
        while total is None or offset < total:
            hint = size if total is None else total
            length = min(ORGFS_BLOB_CHUNK_BYTES, hint - offset) if type(hint) is int and hint > offset else None
            until = time.monotonic() + timeout
            for seconds in self._attempts(timeout, until if deadline is None else min(until, deadline)):
                with suppress(TimeoutError):
                    replies = self.session.query(
                        self._keys.orgfs_blob(digest),
                        encode_request(self.space_id, digest, offset, length,
                                       requester_node=self.node_id, requester_author=self.author),
                        timeout=seconds,
                        all_replies=True,
                    )
                    break
            chosen: bytes | None = None
            decisive: list[dict[str, Any]] = []
            for reply in replies:
                value = _parse(reply.payload)
                if value.get("type") == "orgfs-blob-chunk":
                    chosen = reply.payload
                    break
                if value.get("type") == "orgfs-error" and str(value.get("code")) not in _ABSENCE_CODES:
                    decisive.append(value)
            if chosen is None:
                code = str(decisive[0].get("code")) if decisive else "blob-unavailable"
                raise SyncError(code, "no holder returned a blob chunk", digest=digest,
                                elapsedMs=int((time.monotonic() - started) * 1000))
            try:
                chunk = decode_chunk(chosen)
            except (BlobError, ValueError) as exc:
                raise SyncError("blob-unavailable", str(exc), digest=digest) from exc
            if (exact and chunk["total"] != size) or chunk["offset"] != offset:
                raise SyncError("blob-unavailable", "blob chunk does not match the reply size", digest=digest)
            total = int(chunk["total"])
            chunks.append(chosen)
            offset += int(chunk["length"])
            if total == 0:
                break
        try:
            return assemble(digest, chunks)
        except BlobError as exc:
            raise SyncError("blob-unavailable", str(exc), digest=digest) from exc


__all__ = ["SyncBlobMixin"]
