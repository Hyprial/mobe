"""One bounded authority for blob references shared by every orgfs space.

The blob-authority actor child owns command admission. A single bounded effect worker
owns the underlying BlobStore connection and filesystem operations, keeping SQL
and fsync away from transport callbacks and facade transactions.

The actor and lane callbacks hold the authority weakly. Python clears those
references before it finalizes a collected authority, so no callback can settle
an outstanding call after that. Close then ends those calls itself, and a
completion that finds no owner answers ``OwnerGone``, so the worker can exit
(#2872). The outcome of such a call is unknown: it may have been written. A call
that had not begun, an ordinary write included, is not executed any more. For a
registration the next start repeats it from the space's directory.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import threading
import time
import uuid
import weakref
from typing import TYPE_CHECKING, Any, Mapping, cast

from mobe.kernel import (
    ActorEvent,
    ActorEventKind,
    ActorSpec,
    AdmissionResult)
from mobe.kernel import EffectCompleted, EffectRequest, OwnerGone, release_off_turn

if TYPE_CHECKING:
    from mobe.kernel import ActorHost, EffectLane

from mobe.core.edge.adapters.storage.replicated_spaces.composition.vocabulary import OrgFsActorHostCustody

from mobe.core.edge.adapters.storage.replicated_spaces.storage.blobs  import (
    BlobError,
    BlobIntegrityError,
    BlobMissing,
    BlobPayload,
    BlobRangeError,
    BlobStore)
from mobe.core.edge.adapters.storage.replicated_spaces.storage.known_spaces import read_known_spaces


_BLOB_QUEUE_CAPACITY = 64
_BLOB_CALL_TIMEOUT = 60.0
_RECLAIM_LIST_TIMEOUT = 0.050
@dataclass(frozen=True, slots=True)
class _PutBlob:
    space_id: str
    data: bytes
    reason: str


@dataclass(frozen=True, slots=True)
class _GetBlob:
    space_id: str
    digest: str


@dataclass(frozen=True, slots=True)
class _HasBlob:
    digest: str


@dataclass(frozen=True, slots=True)
class _ContainsBlob:
    digest: str


@dataclass(frozen=True, slots=True)
class _PinBlob:
    space_id: str
    digest: str
    reason: str


@dataclass(frozen=True, slots=True)
class _ListBlobReferences:
    space_id: str | None
    digest: str | None


@dataclass(frozen=True, slots=True)
class _FindOtherBlobReferences:
    space_id: str
    digest: str


@dataclass(frozen=True, slots=True)
class _ReleaseBlob:
    space_id: str
    digest: str
    keep_reason: str | None


@dataclass(frozen=True, slots=True)
class _UnpinBlob:
    space_id: str
    digest: str
    reason: str


@dataclass(frozen=True, slots=True)
class _QueueReclaims:
    space_id: str | None
    digests: tuple[str, ...]
    reason: str | None
    retire: bool = False


@dataclass(frozen=True, slots=True)
class _RegisterKnownSpaces:
    space_ids: frozenset[str]


@dataclass(frozen=True, slots=True)
class _ListReclaims:
    after: str
    limit: int


@dataclass(slots=True)
class _ReclaimBlobs:
    unused: tuple[str, ...]
    retained: tuple[str, ...]
    deadline: float
    opened: frozenset[str] | None = None
    fence: threading.Lock = field(default_factory=threading.Lock)
    unlinked: threading.Event = field(default_factory=threading.Event)
    processed: int = 0
    cancelled: bool = False


@dataclass(frozen=True, slots=True)
class _ReadBlobChunk:
    request: bytes
    require_reference: bool = False


@dataclass(frozen=True, slots=True)
class _ReadBlobChunkAlias:
    request: bytes


@dataclass(frozen=True, slots=True)
class _HandleBlobRequest:
    request: bytes


_BlobOperation = (
    _PutBlob
    | _GetBlob
    | _HasBlob
    | _ContainsBlob
    | _PinBlob
    | _ListBlobReferences
    | _FindOtherBlobReferences
    | _ReleaseBlob
    | _UnpinBlob
    | _QueueReclaims
    | _RegisterKnownSpaces
    | _ListReclaims
    | _ReclaimBlobs
    | _ReadBlobChunk
    | _ReadBlobChunkAlias
    | _HandleBlobRequest
)


@dataclass(frozen=True, slots=True)
class _BlobCommand:
    operation_id: str
    generation: int
    operation: _BlobOperation


@dataclass(frozen=True, slots=True)
class _BlobFailure:
    error_type: str
    message: str
    code: str | None = None
    details: tuple[tuple[str, object], ...] = ()


@dataclass(frozen=True, slots=True)
class _BlobResult:
    operation_id: str
    generation: int
    result: object = None
    error: _BlobFailure | None = None


@dataclass(frozen=True, slots=True)
class _BlobExecution:
    value: object = None
    error: _BlobFailure | None = None


@dataclass(slots=True)
class _Waiter:
    done: threading.Event
    result: object = None
    error: _BlobFailure | None = None


class BlobAuthority:
    """Shared blob facade with bounded admission and one storage owner."""

    def __init__(
        self,
        state_root: Path | str,
        *,
        actor_host: ActorHost | None = None,
        actor_host_factory: Any = None,
    ) -> None:
        self._actor_hosts = OrgFsActorHostCustody(
            actor_host, host_factory=actor_host_factory
        )
        self._store = BlobStore(state_root)
        self.state_root = self._store.state_root
        self.blob_root = self._store.blob_root
        self._waiters: dict[str, _Waiter] = {}
        self._calls: dict[str, _BlobCommand] = {}
        self._submitted: set[str] = set()
        self._lock = threading.Lock()
        self._drained = threading.Condition(self._lock)
        self._closing = False
        self._closed = False
        self._generation = 1
        self._owner_ref = owner_ref = weakref.ref(self)

        def actor_event(event: ActorEvent) -> None:
            owner = owner_ref()
            if owner is not None:
                owner._on_actor_event(event)

        host = self._actor_hosts.host

        def handle_command(command: object) -> None:
            owner = owner_ref()
            if owner is not None:
                owner._on_command(command)

        def execute_call(call: _BlobCommand) -> _BlobExecution:
            owner = owner_ref()
            return (
                owner._execute(call)
                if owner is not None
                else _BlobExecution(error=BlobError("blob authority is closed"))
            )

        def complete_call(
            completion: EffectCompleted[_BlobExecution],
        ) -> AdmissionResult | OwnerGone:
            owner = owner_ref()
            return (
                owner._complete_effect(completion)
                if owner is not None
                else OwnerGone("blob authority was collected")
            )

        self._cell = host.spawn(
            ActorSpec(
                "orgfs-blob-authority",
                lambda: handle_command,
                mailbox_capacity=_BLOB_QUEUE_CAPACITY,
                supervision_profile="state_authority",
                event_sink=actor_event,
            )
        )
        self._effects: EffectLane[_BlobCommand, _BlobExecution] = host.effect_lane(
            name="orgfs-blob-effects",
            execute=execute_call,
            complete=complete_call,
            capacity=_BLOB_QUEUE_CAPACITY,
            workers=1,
        )

    def _on_command(self, command: object) -> None:
        if isinstance(command, _BlobCommand):
            with self._lock:
                if command.generation != self._generation:
                    return
            admitted = self._effects.submit(
                EffectRequest(command.operation_id, command.generation, command)
            )
            if admitted is not AdmissionResult.ACCEPTED:
                self._complete(
                    _BlobResult(
                        command.operation_id,
                        command.generation,
                        error=_BlobFailure(
                            "BlobError",
                            "blob authority effect lane is "
                            + ("full" if admitted is AdmissionResult.OVERLOADED else "closed"),
                        ),
                    )
                )
            else:
                with self._lock:
                    self._submitted.add(command.operation_id)
            return
        if isinstance(command, _BlobResult):
            self._complete(command)
            self._effects.acknowledge(command.operation_id, command.generation)
            return
        raise TypeError(f"unsupported blob authority command: {type(command).__name__}")

    def _complete(self, result: _BlobResult) -> None:
        with self._lock:
            call = self._calls.get(result.operation_id)
            if call is None or result.generation != call.generation:
                return
            waiter = self._waiters.pop(result.operation_id, None)
            self._calls.pop(result.operation_id, None)
            self._submitted.discard(result.operation_id)
            self._drained.notify_all()
        if waiter is None:
            return
        waiter.result = result.result
        waiter.error = result.error
        waiter.done.set()

    def _on_actor_event(self, event: ActorEvent) -> None:
        if (
            event.handle.name != "orgfs-blob-authority"
            or event.kind is not ActorEventKind.CHILD_RESTARTED
        ):
            return
        with self._lock:
            if event.generation <= self._generation:
                return
            self._generation = event.generation
            replay = tuple(
                _BlobCommand(
                    call.operation_id,
                    event.generation,
                    call.operation,
                )
                for operation_id, call in self._calls.items()
                if operation_id not in self._submitted
            )
            for call in replay:
                self._calls[call.operation_id] = call
        # Only commands still in the old authority mailbox are replayed.
        # Commands already admitted to the effect lane retain their original
        # token and completion; their I/O is never repeated after a restart.
        for call in replay:
            if self._cell.tell(call) is AdmissionResult.CLOSED:
                return

    def _execute(self, call: _BlobCommand) -> _BlobExecution:
        try:
            operation = call.operation
            if isinstance(operation, _PutBlob):
                value = self._store.put(
                    operation.space_id, operation.data, reason=operation.reason
                )
            elif isinstance(operation, _GetBlob):
                value = self._store.get(operation.space_id, operation.digest)
            elif isinstance(operation, _HasBlob):
                value = self._store.has(operation.digest)
            elif isinstance(operation, _ContainsBlob):
                value = self._store.contains(operation.digest)
            elif isinstance(operation, _PinBlob):
                value = self._store.pin(
                    operation.space_id, operation.digest, operation.reason
                )
            elif isinstance(operation, _ListBlobReferences):
                value = self._store.references(operation.space_id, operation.digest)
            elif isinstance(operation, _FindOtherBlobReferences):
                value = self._store.referenced_elsewhere(
                    operation.space_id, operation.digest
                )
            elif isinstance(operation, _ReleaseBlob):
                value = self._store.release(operation.space_id, operation.digest, keep_reason=operation.keep_reason)
            elif isinstance(operation, _UnpinBlob):
                value = self._store.unpin(
                    operation.space_id, operation.digest, operation.reason
                )
            elif isinstance(operation, _QueueReclaims):
                value = self._store.queue_reclaims(operation.space_id, operation.digests, operation.reason, retire=operation.retire)
            elif isinstance(operation, _RegisterKnownSpaces):
                value = self._store._register_known_spaces(operation.space_ids)
            elif isinstance(operation, _ListReclaims):
                value = self._store.reclaim_candidates(operation.after, operation.limit)
            elif isinstance(operation, _ReclaimBlobs):
                value = self._execute_reclaim(operation)
            elif isinstance(operation, _ReadBlobChunk):
                read = self._store.get_referenced_chunk if operation.require_reference else self._store.get_chunk
                value = read(operation.request)
            elif isinstance(operation, _ReadBlobChunkAlias):
                value = self._store.chunk(operation.request)
            elif isinstance(operation, _HandleBlobRequest):
                value = self._store.handle_request(operation.request)
            else:
                raise TypeError(f"unsupported blob command: {type(operation).__name__}")
        except BaseException as error:
            return _BlobExecution(error=self._freeze_error(error))
        return _BlobExecution(value=value)

    def _execute_reclaim(self, operation: _ReclaimBlobs) -> bool | None:
        try:
            with operation.fence:
                if operation.cancelled or time.monotonic() >= operation.deadline:
                    return None
                unlinked = self._store._unlink_reclaims(operation.unused, operation.deadline, operation.opened)
                if unlinked is None:
                    return False
                processed, directories = unlinked
                completed = operation.retained + processed
                operation.processed = len(completed)
        finally:
            operation.unlinked.set()
        self._store._finish_reclaims(completed, directories)

    @staticmethod
    def _freeze_error(error: BaseException) -> _BlobFailure:
        code = getattr(error, "code", None)
        details = getattr(error, "details", {})
        frozen = (
            tuple(
                sorted(
                    (str(key), BlobAuthority._freeze_value(value))
                    for key, value in dict(details).items()
                )
            )
            if isinstance(details, Mapping)
            else ()
        )
        return _BlobFailure(type(error).__name__, str(error), code, frozen)

    @staticmethod
    def _freeze_value(value: object) -> object:
        if isinstance(value, Mapping):
            return tuple(
                sorted(
                    (str(key), BlobAuthority._freeze_value(item))
                    for key, item in value.items()
                )
            )
        if isinstance(value, (list, tuple)):
            return tuple(BlobAuthority._freeze_value(item) for item in value)
        if isinstance(value, (set, frozenset)):
            return tuple(sorted(BlobAuthority._freeze_value(item) for item in value))
        if value is None or isinstance(value, (str, int, float, bool, bytes)):
            return value
        return str(value)

    @staticmethod
    def _restore_error(error: _BlobFailure) -> BaseException:
        details = dict(error.details)
        if error.error_type == "BlobMissing":
            return BlobMissing(str(details.get("digest", "")))
        if error.error_type == "BlobRangeError":
            return BlobRangeError(error.message, details=details)
        if error.error_type == "BlobIntegrityError":
            return BlobIntegrityError(error.message, details=details)
        if error.error_type == "ValueError":
            return ValueError(error.message)
        if error.error_type == "FileNotFoundError":
            return FileNotFoundError(error.message)
        return BlobError(error.message, details=details)

    def _complete_effect(
        self, completion: EffectCompleted[_BlobExecution]
    ) -> AdmissionResult:
        execution = completion.result
        return self._cell.tell(
            _BlobResult(
                completion.operation_id,
                completion.generation,
                result=execution.value if execution is not None else None,
                error=(
                    execution.error
                    if execution is not None and execution.error is not None
                    else (
                        _BlobFailure(
                            "BlobError",
                            "blob effect failed",
                            details=(("kind", completion.error),),
                        )
                        if completion.error is not None
                        else None
                    )
                ),
            ),
        )

    def _register_call(
        self, operation: _BlobOperation, call_id: str, waiter: _Waiter, *, reclamation: bool,
    ) -> _BlobCommand | None:
        """Register a call under the authority lock."""
        if self._closing or self._closed:
            raise BlobError("blob authority is closed")
        if reclamation and self._waiters:
            return None
        command = _BlobCommand(call_id, self._generation, operation)
        self._waiters[call_id] = waiter
        self._calls[call_id] = command
        return command

    def _call(self, operation: _BlobOperation) -> Any:
        call_id = uuid.uuid4().hex
        waiter = _Waiter(threading.Event())
        try_admission = isinstance(operation, (_ListReclaims, _ReclaimBlobs, _RegisterKnownSpaces))
        if try_admission:
            if not self._lock.acquire(blocking=False):
                return None
            try:
                command = self._register_call(operation, call_id, waiter, reclamation=True)
            finally:
                self._lock.release()
        else:
            with self._lock:
                command = self._register_call(operation, call_id, waiter, reclamation=False)
        if command is None:
            return None
        while True:
            admitted = self._cell.tell(command)
            if admitted is AdmissionResult.ACCEPTED:
                break
            with self._lock:
                current = self._calls.get(call_id)
                if (
                    admitted is AdmissionResult.CLOSED
                    and current is not None
                    and current.generation != command.generation
                ):
                    command = current
                    continue
                self._waiters.pop(call_id, None)
                self._calls.pop(call_id, None)
            if admitted is AdmissionResult.OVERLOADED:
                raise BlobError("blob authority mailbox is full")
            raise BlobError("blob authority is closed")
        if try_admission:
            return waiter
        if not waiter.done.wait(_BLOB_CALL_TIMEOUT):
            # Timeout reports only that this caller stopped waiting. The
            # accepted operation remains in custody until its completion.
            raise BlobError(
                "blob operation is still in progress",
                details={"operationId": call_id},
            )
        if waiter.error is not None:
            raise self._restore_error(waiter.error)
        return waiter.result

    def known_space_ids(self, *, timeout: float = 0.0) -> frozenset[str] | None:
        return read_known_spaces(self._store.refs_path, timeout)

    def put(self, space_id: str, data: BlobPayload, *, reason: str) -> str:
        return self._call(_PutBlob(space_id, bytes(data), reason))

    def get(self, space_id: str, digest: str) -> bytes:
        return self._call(_GetBlob(space_id, digest))

    def _path(self, digest: str) -> Path:
        """Compatibility path view for local integrity diagnostics."""

        return self._store._path(digest)

    def has(self, digest: str) -> bool:
        return self._call(_HasBlob(digest))

    def contains(self, digest: str) -> bool:
        return self._call(_ContainsBlob(digest))

    def pin(self, space_id: str, digest: str, reason: str) -> None:
        self._call(_PinBlob(space_id, digest, reason))

    def references(
        self, space_id: str | None = None, digest: str | None = None
    ) -> tuple[tuple[str, str, str], ...]:
        return self._call(_ListBlobReferences(space_id, digest))

    def referenced_elsewhere(self, space_id: str, digest: str) -> tuple[str, ...]:
        return self._call(_FindOtherBlobReferences(space_id, digest))

    def release(self, space_id: str, digest: str, *, keep_reason: str | None = None) -> None:
        self._call(_ReleaseBlob(space_id, digest, keep_reason))

    def unpin(self, space_id: str, digest: str, reason: str) -> None:
        self._call(_UnpinBlob(space_id, digest, reason))

    def queue_reclaims(self, space_id: str | None, digests: tuple[str, ...], reason: str | None = None) -> None:
        if digests:
            self._call(_QueueReclaims(space_id, digests, reason))

    def retire_known_space(self, space_id: str) -> None:
        self._call(_QueueReclaims(space_id, (), None, retire=True))

    def pending_reclaim_count(self) -> int:
        return self._store.pending_reclaim_count()

    def request_reclaim_page(self, after: str, limit: int) -> _Waiter | None:
        return self._call(_ListReclaims(after, limit))

    def read_reclaim_page(self, receipt: _Waiter) -> tuple[str, ...] | None:
        if not self.reclaim_finished(receipt, _RECLAIM_LIST_TIMEOUT):
            return None
        return cast(tuple[str, ...], receipt.result)

    def reclaim_candidates(self, after: str = "", limit: int = 32) -> tuple[str, ...] | None:
        receipt = self.request_reclaim_page(after, limit)
        return None if receipt is None else self.read_reclaim_page(receipt)

    def try_reclaim(
        self, unused: tuple[str, ...], retained: tuple[str, ...], deadline: float,
        *, opened: frozenset[str] | None = None,
    ) -> tuple[int, _Waiter] | None:
        """Fence cancellation from before admission until unlink has finished or cannot start.

        The guarantee covers one interruption during the call or its cleanup.
        """
        operation = _ReclaimBlobs(unused, retained, deadline, opened=opened)

        def cancel() -> None:
            with operation.fence:
                operation.cancelled = True

        try:
            try:
                receipt = self._call(operation)
                if receipt is not None:
                    operation.unlinked.wait(max(0.0, deadline - time.monotonic()))
            finally:
                cancel()
        except BaseException:
            cancel()
            raise
        return None if receipt is None else (operation.processed, receipt)

    def reclaim_finished(self, receipt: _Waiter, timeout: float) -> bool:
        if not receipt.done.wait(timeout):
            return False
        if receipt.error is not None:
            raise self._restore_error(receipt.error)
        return True

    @staticmethod
    def _freeze_request(request: bytes | Mapping[str, Any]) -> bytes:
        if isinstance(request, Mapping):
            return json.dumps(
                dict(request), sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        return bytes(request)

    def get_chunk(self, request: bytes | Mapping[str, Any]) -> bytes:
        return self._call(_ReadBlobChunk(self._freeze_request(request)))

    def get_referenced_chunk(self, request: bytes | Mapping[str, Any]) -> bytes | None:
        return self._call(_ReadBlobChunk(self._freeze_request(request), require_reference=True))

    def chunk(self, request: bytes | Mapping[str, Any]) -> bytes:
        return self._call(_ReadBlobChunkAlias(self._freeze_request(request)))

    def handle_request(self, request: bytes | Mapping[str, Any]) -> bytes:
        return self._call(_HandleBlobRequest(self._freeze_request(request)))


    def close(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._lock:
            if self._closed:
                return True
            self._closing = True
            if self._owner_ref() is None:
                self._end_unreachable_calls()
        with self._drained:
            while self._waiters:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._drained.wait(remaining)
        if not self._effects.close(max(0.0, deadline - time.monotonic())):
            return False
        if not self._cell.stop(
            timeout=max(0.0, deadline - time.monotonic())
        ):
            return False
        self._store.close()
        if not self._actor_hosts.shutdown(max(0.0, deadline - time.monotonic())):
            return False
        with self._lock:
            self._generation += 1
            self._closed = True
        return True

    def _end_unreachable_calls(self) -> None:
        """End, under the lock, the calls of a collected authority; no callback can reach them."""
        for waiter in self._waiters.values():
            waiter.error = _BlobFailure("BlobError", "outcome unknown: blob authority was collected")
            waiter.done.set()
        self._waiters.clear()
        self._calls.clear()
        self._submitted.clear()

    def __enter__(self) -> "BlobAuthority":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            release_off_turn(self.close)
        except Exception:
            pass


class KnownSpaceInventory:
    """Per-runtime inventory state guarded by the facade lock.

    Retirement takes that lock before submitting its SQL without it. Publication under the same
    lock puts any earlier registration in the effect lane before the removal.
    """

    def __init__(self) -> None:
        self.complete = False
        self.pending: set[str] = set()
        self._initialized = False
        self._write: tuple[frozenset[str], _Waiter] | None = None

    def retire(self, space_id: str) -> None:
        """Invalidate this ID's pending work before its durable row is removed."""
        self.pending.discard(space_id)
        if self._write is not None:
            written, receipt = self._write
            self._write = written.difference({space_id}), receipt

    def flush(self, blobs: BlobAuthority, *, retiring: frozenset[str] = frozenset()) -> None:
        """Poll the previous receipt and try to submit eligible IDs without waiting."""
        if self._write is not None:
            written, receipt = self._write
            if not receipt.done.is_set():
                return
            self._write = None
            if receipt.error is None:
                self._initialized = True
                self.pending.difference_update(written)
        eligible = frozenset(self.pending.difference(retiring))
        if not eligible and self._initialized:
            return
        try:
            receipt = blobs._call(_RegisterKnownSpaces(eligible))
        except BlobError:
            return
        if receipt is not None:
            self._write = eligible, receipt
