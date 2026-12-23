# Decision record (#1833, O2a, design docs/design/orgfs-space-cost-2026-12-21.md §2):
# - One node has one handler for pulls and one for blocks, whatever number of
#   spaces it holds.  Both belong to the directory: they are declared before
#   any space is bound and announced, and retired before the spaces close.
#   When one of the two cannot be declared the other is retired, no space is
#   bound, and maintenance tries again.  The transport authority replays both
#   after a rebuild.
# - A pull names its space in the key and in the body, a block request only in
#   the body.  The body is decoded first, so a malformed one never reaches the
#   space table.  The table is read once for the answer and never opens a
#   space.  When it no longer names the same object afterwards, the answer is
#   dropped and the requester reads ``unavailable``: content of a space that
#   was removed meanwhile is not sent.
# - Every request gets a frame.  Silence would count as "device offline"
#   against all spaces of this node; a refusal counts for its space only.
#   Pull refusals are ``sync-error`` frames and block refusals ``orgfs-error``
#   frames; the codes are listed in contract/wire/orgfs-sync.md and in
#   ``SYNC_REFUSALS`` and ``BLOB_REFUSALS``.  Any other failure is
#   ``unavailable``; its text stays in the local log.
# - A pull for a space this node does not hold is refused with
#   ``no-holder-online``: the org join of released versions repeats that code
#   and stops at any other.  They pause this node for it as they do for
#   silence; a newer requester counts it for the space only.
# - Closing waits for the requests in progress before it retires a handler:
#   the transport drops the answer of a retired one.  Requests that come
#   meanwhile read ``unavailable`` and are not waited for.
# - A declaration that times out can still finish later, and the transport
#   gives no handle to retire it.  Handlers of a failed attempt therefore
#   answer nothing, so a request is never served twice.
# - Lead ruling r2 item 4: a handler of a failed attempt whose retirement
#   fails is kept.  The next declaration and the close retire it first; a
#   close that still cannot retire it fails and keeps it for the next close.
#   Once the new pair serves, each maintenance tries again, serialised with
#   open and close; the pair keeps serving meanwhile (lead ruling r3 item 2).
#   Lead ruling r4 item 4: a pass decides under the lock what it does and acts
#   on that decision only; ``_opening`` ends in ``finally``.
"""The two query handlers of one node and the space each request belongs to."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from threading import Condition, Lock
from typing import Any, Final

from mobe.core.edge.adapters.storage.replicated_spaces.storage.blobs import BlobError
from mobe.core.edge.adapters.storage.replicated_spaces.storage.blobs import decode_request as decode_blob_request
from mobe.core.edge.adapters.storage.replicated_spaces.storage.blobs import encode_error as encode_blob_error
from mobe.core.edge.adapters.storage.replicated_spaces.sync import FrameError, decode_request, encode_error
from mobe.core.edge.adapters.storage.replicated_spaces.sync.interface import QueryRefused, SyncLogger
from mobe.core.edge.adapters.storage.replicated_spaces.sync.space import StateSpaceSync
from mobe.core.runtime.ports import KeySpace, Registration, TransportSession

UNKNOWN_SPACE: Final = "unknown-space"
UNAVAILABLE: Final = "unavailable"
NOT_HELD: Final = "no-holder-online"
_COMMON: Final = frozenset({"invalid-argument", UNAVAILABLE, "not-a-member", "busy"})
SYNC_REFUSALS: Final = _COMMON | {NOT_HELD}
BLOB_REFUSALS: Final = _COMMON | {UNKNOWN_SPACE, "unknown-blob", "out-of-range"}

_MESSAGES: Final = {
    UNKNOWN_SPACE: "this node does not hold the space",
    UNAVAILABLE: "the space cannot be served now",
}

NODE_HANDLERS: Final = 2

Frames = Iterable[tuple[str, bytes]]
FindSpace = Callable[[str], StateSpaceSync | str]


class NodeQueries:
    """Declares both handlers, finds the space of a request and answers it.

    ``find`` returns the sync that serves a space, or the refusal code when
    none does.
    """

    def __init__(self, node_id: str, find: FindSpace, logger: SyncLogger) -> None:
        self._node_id = node_id
        self._find = find
        self._log = logger
        self._keys = KeySpace()
        self._state = Condition(Lock())
        self._attempt: object | None = None
        self._registrations: list[Registration] = []
        self._unretired: list[Registration] = []
        self._declared = 0
        self._opening = False
        self._ready = False
        self._closing = False
        self._failing = False
        self._running = 0

    @property
    def ready(self) -> bool:
        with self._state:
            return self._ready

    @property
    def missing(self) -> int:
        """How many of the two handlers still need a declaration."""

        with self._state:
            return 0 if self._ready else NODE_HANDLERS - self._declared

    def open(self, session: TransportSession) -> bool:
        """Declare both handlers unless they are declared; answer whether they are."""

        with self._state:
            if self._opening or self._closing:
                return self._ready
            self._opening = True
            retire_only = self._ready
            attempt = object()
            if not retire_only:
                self._attempt = attempt
        try:
            if retire_only:
                self._retire([])
                with self._state:
                    return self._ready
            return self._declare(session, attempt)
        finally:
            with self._state:
                self._opening = False
                self._declared = 0
                self._state.notify_all()

    def _declare(self, session: TransportSession, attempt: object) -> bool:
        """Declare both handlers for ``attempt``; retire them again when that fails."""

        self._retire([])
        declared: list[Registration] = []
        failure: Exception | None = None
        try:
            for key, answer in (
                (self._keys.orgfs3_sync_any(self._node_id), self._answer_sync),
                (self._keys.orgfs_blob_any(), self._answer_blob),
            ):
                declared.append(session.declare_query_handler(key, self._handler(attempt, answer)))
                with self._state:
                    self._declared = len(declared)
        except Exception as error:  # noqa: BLE001 - maintenance declares again
            failure = error
        with self._state:
            opened = failure is None and not self._closing
            if opened:
                self._registrations = declared
            else:
                self._attempt = None
        if not opened:
            self._retire(declared)
        with self._state:
            self._declared = 0
            self._ready = opened
            report = failure is not None and not self._failing
            self._failing = failure is not None
        if report:
            self._log("warn", "orgfs.queries.not-declared", node=self._node_id,
                      detail=f"{type(failure).__name__}: {failure}")
        return opened

    def close(self, timeout: float) -> bool:
        """Refuse new requests, wait for those in progress, then retire both handlers."""

        with self._state:
            self._closing = True
            self._ready = False
            if not self._state.wait_for(lambda: not self._opening and not self._running, timeout):
                return False
        for held in (self._unretired, self._registrations):
            while held:
                held[-1].close()
                held.pop()
        return True

    def _retire(self, declared: list[Registration]) -> None:
        """Retire handlers of a failed attempt and any kept from before; keep those that fail."""

        with self._state:
            pending, self._unretired = [*self._unretired, *reversed(declared)], []
        kept = []
        for registration in pending:
            try:
                registration.close()
            except Exception as error:  # noqa: BLE001 - its handler answers nothing; retried later
                kept.append(registration)
                self._log("warn", "orgfs.queries.not-retired", node=self._node_id, detail=type(error).__name__)
        with self._state:
            self._unretired.extend(kept)

    def _handler(
        self, attempt: object, answer: Callable[[str, bytes | None, bool], bytes],
    ) -> Callable[[str, bytes | None], Frames]:
        def handle(selector: str, payload: bytes | None) -> Frames:
            with self._state:
                if self._attempt is not attempt:
                    return ()
                admitted = not self._closing
                self._running += admitted
            try:
                return ((selector, answer(selector, payload, admitted)),)
            finally:
                with self._state:
                    self._running -= admitted
                    self._state.notify_all()

        return handle

    def _answer_sync(self, selector: str, payload: bytes | None, admitted: bool) -> bytes:
        parts = selector.split("?", 1)[0].split("/")
        space_id, round_id = parts[-2] if len(parts) > 1 else "", ""
        try:
            request = _decoded(lambda: decode_request(payload, space_id=space_id))
            round_id = request.round
            return self._serve(space_id, admitted, lambda sync: sync.serve_sync(request))
        except Exception as error:  # noqa: BLE001 - every request gets a frame
            refusal = self._refusal(error, _COMMON | {UNKNOWN_SPACE}, space_id)
        return encode_error(space_id=space_id, round=round_id, supplier=self._node_id,
                            code=NOT_HELD if refusal.code == UNKNOWN_SPACE else refusal.code, message=str(refusal))

    def _answer_blob(self, _selector: str, payload: bytes | None, admitted: bool) -> bytes:
        named: dict[str, str] = {}
        try:
            request = _decoded(lambda: decode_blob_request(payload or b""))
            named["spaceId"] = request["spaceId"]
            return self._serve(request["spaceId"], admitted, lambda sync: sync.serve_blob(request))
        except Exception as error:  # noqa: BLE001 - every request gets a frame
            refusal = self._refusal(error, BLOB_REFUSALS, named.get("spaceId", ""))
        return encode_blob_error(refusal.code, str(refusal), {**refusal.details, "nodeId": self._node_id, **named})

    def _serve(self, space_id: str, admitted: bool, answer: Callable[[StateSpaceSync], bytes]) -> bytes:
        found = self._find(space_id) if admitted else UNAVAILABLE
        if isinstance(found, str):
            raise QueryRefused(found, _MESSAGES[found])
        try:
            frame = answer(found)
        except Exception:
            if self._find(space_id) is not found:
                raise QueryRefused("unavailable", _MESSAGES[UNAVAILABLE]) from None
            raise
        if self._find(space_id) is not found:
            raise QueryRefused("unavailable", _MESSAGES[UNAVAILABLE])
        return frame

    def _refusal(self, error: Exception, known: frozenset[str], space_id: str) -> QueryRefused:
        """What the requester reads; the text of an unexpected error stays here."""

        if isinstance(error, BlobError) and error.code in known:
            return QueryRefused(error.code, str(error), **error.details)
        if isinstance(error, QueryRefused) and error.code in known:
            return error
        self._log("warn", "orgfs.sync.serve-failed", spaceId=space_id, detail=f"{type(error).__name__}: {error}")
        return QueryRefused("unavailable", _MESSAGES[UNAVAILABLE])


def _decoded(decode: Callable[[], Any]) -> Any:
    """The request, or a refusal that says it is malformed."""

    try:
        return decode()
    except BlobError:
        raise
    except (FrameError, TypeError, ValueError) as error:
        raise QueryRefused("invalid-argument", str(error)) from error


class RuntimeNodeQueries:
    """The node's query handlers as part of the OrgFS runtime."""

    def _init_node_queries(self) -> None:
        self._node_queries = NodeQueries(self.node_id, self._serving_sync, self._log)

    def _open_node_queries(self) -> bool:
        with self._resource_lock:
            session = self._session
            if self._closing or session is None:
                return False
        return self._node_queries.open(session)

    def _serving_sync(self, space_id: str) -> Any:
        """The sync that serves a space now, or why there is none; opens nothing."""

        with self._join_locks_guard:
            joining = space_id in self._join_locks
        with self._resource_lock:
            sync = self._meshes.get(space_id)
            creating = space_id in self._mesh_creations
            purging = space_id in self._purging_spaces
        if purging:
            present = sync is not None or space_id in self.stores or self._intent_path(space_id).exists()
            return UNAVAILABLE if present else UNKNOWN_SPACE
        if sync is not None:
            return sync
        if joining or creating or space_id in self.stores or space_id in self.facade._refused_spaces:
            return UNAVAILABLE
        return UNKNOWN_SPACE


__all__ = ["BLOB_REFUSALS", "NOT_HELD", "SYNC_REFUSALS", "UNAVAILABLE", "UNKNOWN_SPACE", "NodeQueries", "RuntimeNodeQueries"]
