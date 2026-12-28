"""One device registration and caller-driven pulls for shared conversation files."""

import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from enum import Enum
from threading import RLock
from uuid import uuid4

from mobe.core.runtime.ports import KeySpace, Registration, StorageError, TransportSession

from . import wire
from .ports import DeviceAuthenticationRejected, DeviceSeal, SyncAdmission, SyncDocuments
from .wire import Challenge, InvalidFrame

_FAILURES = (OSError, RuntimeError, StorageError, ValueError)
_RECENT_CHALLENGES = 1024
_PENDING_CONFIRMATIONS = 128
_CONFIRMATION_TTL = 30.0


class PullResult(Enum):
    COMPLETE = "complete"
    RETRY = "retry"
    CONFLICT = "conflict"


@dataclass(slots=True)
class _Conflict:
    nonce: str
    instances: set[str]
    awaiting: set[str]
    needs_recheck: bool = False


@dataclass(slots=True)
class _PendingConfirmation:
    instances: set[str]
    expires_at: float


class ConversationSyncChannel:
    """Compose with an organization-scoped transport and local, synchronous ports.

    The caller owns scheduling and the transport session. If the registration
    outcome is unknown, the caller must rebuild its session before retrying
    construction. The failed channel stays inactive even if the registration
    succeeds later and occupies capacity in that session.

    The conflict callback records a local signal using the affected device ID.
    It must tolerate retry after an uncertain outcome and must never perform
    network I/O.
    """

    def __init__(
        self,
        *,
        session: TransportSession,
        org: str,
        device: str,
        seal: DeviceSeal,
        documents: SyncDocuments,
        admission: SyncAdmission,
        on_conflict: Callable[[str], None],
        timeout: float = 3.0,
    ):
        if not wire.name(org) or not wire.name(device) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("invalid conversation sync channel configuration")
        self._session = session
        self._keys = KeySpace()
        self._org = org
        self._device = device
        self._instance = uuid4().hex
        self._seal = seal
        self._documents = documents
        self._admission = admission
        self._on_conflict = on_conflict
        self._timeout = timeout
        self._lock = RLock()
        self._closed = False
        self._local_conflict = False
        self._conflicts: dict[str, _Conflict] = {}
        self._reported: set[str] = set()
        self._answered: deque[tuple[str, str, str]] = deque(maxlen=_RECENT_CHALLENGES)
        self._pending: OrderedDict[tuple[str, str, str], _PendingConfirmation] = OrderedDict()
        self._key = self._keys.conversation_sync(device)
        self._registration: Registration | None = None
        registration = session.declare_query_handler(self._key, self._answer)
        with self._lock:
            self._registration = registration

    def close(self) -> None:
        with self._lock:
            self._closed = True
            registration = self._registration
            self._registration = None
        if registration is not None:
            try:
                registration.close()
            except _FAILURES:
                with self._lock:
                    self._registration = registration
                raise

    def _stopped(self, peer: str, *, control: bool = False) -> PullResult | None:
        with self._lock:
            if self._closed or self._registration is None:
                return PullResult.RETRY
            if not control and (self._local_conflict or peer in self._conflicts):
                return PullResult.CONFLICT
        return None

    def _allowed(self, peer: str, conversation: str | None = None, *, control: bool = False) -> bool:
        return (
            peer != self._device and self._stopped(peer, control=control) is None
            and self._admission.device_active(self._device) and self._admission.device_active(peer)
            and (conversation is None or self._admission.can_sync(peer, conversation))
            and self._stopped(peer, control=control) is None
        )

    def _seal_frame(self, peer: str, frame: bytes) -> bytes:
        packet = self._seal.seal(peer, frame)
        if not isinstance(packet, bytes) or not 0 < len(packet) <= wire.MAX_PACKET_BYTES:
            raise InvalidFrame("sealed frame exceeds limit")
        return packet

    def _open_frame(self, packet: bytes | None) -> tuple[str, Challenge, str | None, object]:
        if packet is None or not 0 < len(packet) <= wire.MAX_PACKET_BYTES:
            raise InvalidFrame("sealed frame exceeds limit")
        try:
            opened = self._seal.open(packet)
        except DeviceAuthenticationRejected as exc:
            raise InvalidFrame("device authentication failed") from exc
        if opened is None:
            raise InvalidFrame("device authentication failed")
        sender, content = opened
        challenge, responder, body = wire.read_frame(content)
        return sender, challenge, responder, body

    def _request(
        self, challenge: Challenge, body: object,
    ) -> tuple[dict[str, list[object]], bool]:
        peer = challenge.recipient
        control = challenge.control
        if not self._allowed(peer, challenge.conversation, control=control):
            return {}, False
        key = self._keys.conversation_sync(peer)
        packet = self._seal_frame(peer, challenge.frame(body))
        if not self._allowed(peer, challenge.conversation, control=control):
            return {}, False
        errors: list[str] = []
        deadline = time.monotonic() + self._timeout
        samples = self._session.query(key, packet, timeout=self._timeout, errors=errors, all_replies=True)
        complete = not errors and time.monotonic() < deadline
        if len(samples) > wire.MAX_REPLIES or not self._allowed(peer, challenge.conversation, control=control):
            return {}, False
        replies: dict[str, list[object]] = {}
        for sample in samples:
            try:
                if sample.key != key or sample.kind != "put":
                    raise InvalidFrame("reply outside its query key")
                sender, context, responder, payload = self._open_frame(sample.payload)
                if sender != peer or context != challenge or responder is None:
                    raise InvalidFrame("reply outside its authenticated challenge")
                replies.setdefault(responder, []).append(payload)
            except _FAILURES:
                complete = False
        return replies, complete

    def _remember_conflict(self, challenge: Challenge, instances: set[str]) -> None:
        peer = challenge.recipient
        with self._lock:
            if not self._allowed(peer, challenge.conversation):
                return
            self._conflicts[peer] = _Conflict(challenge.nonce, instances, set(instances))

    def _report_conflict(self, device: str) -> bool:
        with self._lock:
            if self._closed:
                return False
            if device not in self._reported:
                try:
                    self._on_conflict(device)
                except _FAILURES:
                    return False
                self._reported.add(device)
        return True

    def _notify_conflict(self, peer: str) -> None:
        with self._lock:
            conflict = self._conflicts.get(peer)
        if conflict is None:
            return
        self._report_conflict(peer)
        with self._lock:
            awaiting = set(conflict.awaiting)
            needs_recheck = conflict.needs_recheck
        if not awaiting:
            return
        nonce = conflict.nonce
        operation = "conflict"
        instances = sorted(conflict.instances)
        try:
            if needs_recheck:
                nonce = uuid4().hex
                probe = Challenge(self._org, self._device, peer, self._instance, nonce, "conflict_probe")
                replies, complete = self._request(probe, instances)
                awaiting.intersection_update(self._acknowledgements(replies))
                if not complete or not awaiting:
                    return
                operation = "conflict_confirm"
            notice = Challenge(self._org, self._device, peer, self._instance, nonce, operation)
            replies, complete = self._request(notice, instances)
        except _FAILURES:
            return
        if complete:
            with self._lock:
                conflict.awaiting.difference_update(awaiting.intersection(self._acknowledgements(replies)))
                conflict.needs_recheck = bool(conflict.awaiting)

    @staticmethod
    def _acknowledgements(replies: dict[str, list[object]]) -> set[str]:
        return {instance for instance, bodies in replies.items() if all(body is None for body in bodies)}

    def _fetch(self, peer: str, operation: str, conversation: str | None = None, body: object = None) -> bytes:
        challenge = Challenge(self._org, self._device, peer, self._instance, uuid4().hex, operation, conversation)
        replies, complete = self._request(challenge, body)
        if len(replies) > 1:
            self._remember_conflict(challenge, set(replies))
            raise InvalidFrame("multiple device instances answered")
        if not replies or not complete:
            raise InvalidFrame("incomplete exchange")
        limit = wire.MAX_CATALOG_BYTES if operation == "catalog" else wire.MAX_DELTA_BYTES
        return wire.assemble(next(iter(replies.values())), limit)

    def pull(self, peer: str) -> PullResult:
        """Pull a catalog and deltas; a retry always reads fresh durable vectors."""
        try:
            if not wire.name(peer):
                return PullResult.RETRY
            if not self._allowed(peer):
                return self._failed_pull(peer)
            catalog = wire.read_catalog(self._fetch(peer, "catalog"))
            result = PullResult.COMPLETE
            for conversation in catalog:
                if not self._allowed(peer):
                    return self._failed_pull(peer)
                if not self._admission.can_sync(peer, conversation):
                    continue
                try:
                    self._pull_document(peer, conversation)
                except _FAILURES:
                    if self._stopped(peer) is not None:
                        return self._failed_pull(peer)
                    result = PullResult.RETRY
            if not self._allowed(peer):
                return self._failed_pull(peer)
            return result
        except _FAILURES:
            return self._failed_pull(peer)

    def _pull_document(self, peer: str, conversation: str) -> None:
        if not self._allowed(peer, conversation):
            raise InvalidFrame("conversation admission changed")
        vector = self._documents.state_vector(conversation)
        delta = self._fetch(peer, "delta", conversation, wire.encode_bytes(vector, wire.MAX_VECTOR_BYTES))
        with self._lock:
            if not self._allowed(peer, conversation):
                raise InvalidFrame("conversation admission changed")
            if delta:
                self._documents.merge(conversation, delta)

    def _failed_pull(self, peer: str) -> PullResult:
        status = self._stopped(peer)
        if status is PullResult.CONFLICT:
            with self._lock:
                local_conflict = self._local_conflict
            if local_conflict:
                self._report_conflict(self._device)
            self._notify_conflict(peer)
        return status or PullResult.RETRY

    def _catalog(self, peer: str) -> list[str] | None:
        names = set()
        for conversation in self._documents.list_conversations():
            if not wire.name(conversation):
                raise InvalidFrame("invalid local conversation name")
            if self._admission.can_sync(peer, conversation):
                names.add(conversation)
                if len(names) > wire.MAX_CATALOG_ENTRIES:
                    return None
        return sorted(names)

    def _conflict_control(self, challenge: Challenge, body: object) -> bool:
        """Acknowledge a probe or apply a notice for this original responder."""
        instances = wire.read_instances(body)
        if self._instance not in instances:
            return False
        key = challenge.sender, challenge.instance, challenge.nonce
        with self._lock:
            if not self._allowed(challenge.sender, control=True):
                return False
            if challenge.operation != "conflict":
                now = time.monotonic()
                pending = self._pending.get(key)
                if pending is None and challenge.operation == "conflict_probe":
                    self._pending[key] = _PendingConfirmation(instances, now + _CONFIRMATION_TTL)
                    if len(self._pending) > _PENDING_CONFIRMATIONS:
                        self._pending.popitem(last=False)
                    return True
                if pending is None or pending.instances != instances or now >= pending.expires_at:
                    return False
                if challenge.operation == "conflict_probe":
                    return True
            elif key not in self._answered:
                return False
            self._local_conflict = True
        return self._report_conflict(self._device)

    def _answer(self, key: str, packet: bytes | None) -> Iterator[tuple[str, bytes]]:
        try:
            with self._lock:
                if self._closed or self._registration is None or key != self._key:
                    return
            peer, challenge, responder, body = self._open_frame(packet)
            if (
                responder is not None or peer != challenge.sender
                or challenge.org != self._org or challenge.recipient != self._device
            ):
                return
            control = challenge.control
            if not self._allowed(peer, challenge.conversation, control=control):
                return
            if control:
                if self._conflict_control(challenge, body):
                    yield from self._reply(challenge, (None,))
                return
            if challenge.operation == "catalog":
                if body is not None:
                    return
                catalog = self._catalog(peer)
                data = wire.encode(catalog) if catalog is not None else None
                yield from self._reply(challenge, wire.chunks(data, wire.MAX_CATALOG_BYTES), catalog or ())
            else:
                if challenge.conversation is None:
                    return
                vector = wire.decode_bytes(body, wire.MAX_VECTOR_BYTES)
                delta = self._documents.delta(challenge.conversation, vector)
                yield from self._reply(challenge, wire.chunks(delta, wire.MAX_DELTA_BYTES))
        except _FAILURES:
            return

    def _reply(
        self, challenge: Challenge, replies: Iterable[object], catalog: Iterable[str] = (),
    ) -> Iterator[tuple[str, bytes]]:
        peer = challenge.sender
        control = challenge.control

        def permitted() -> bool:
            return all(self._admission.can_sync(peer, conversation) for conversation in catalog) and self._allowed(
                peer, challenge.conversation, control=control,
            )

        answered = (peer, challenge.instance, challenge.nonce) if not control else None
        for reply in replies:
            if not permitted():
                return
            packet = self._seal_frame(peer, challenge.frame(reply, responder=self._instance))
            with self._lock:
                if not permitted():
                    return
                if answered is not None:
                    if answered not in self._answered:
                        self._answered.append(answered)
                    answered = None
            yield self._key, packet
