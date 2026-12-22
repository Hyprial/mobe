"""Owner-admitted signed device operations and their durable projection."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager, contextmanager, nullcontext
import hashlib
import json
from typing import Iterator, Protocol

from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.ports import CellIdentity, SpaceRef
from mobe.core.runtime.ports import StorageError
from mobe.core.runtime.ports.interface import OwnerFileSnapshot
from mobe.kernel import ipc_errors, subject_cell_id
from .devices import DeviceEvent, DeviceRegistry
from .document import user_identity_error


class DeviceRecordStore(Protocol):
    """Read or create immutable files in the authenticated writer's owner homes."""

    @property
    def author(self) -> str | None: ...

    def files(self, space_id: str, prefix: str) -> Iterable[tuple[str, OwnerFileSnapshot]]: ...

    def create_or_read(
        self, space_id: str, name: str, content: str,
    ) -> Iterable[OwnerFileSnapshot] | None:
        """Return None for a new file, or the snapshots of all colliding files."""
        ...


class OwnerSpaces(Protocol):
    def home_spaces(self, writer: str) -> tuple[SpaceRef, ...]: ...

    def private_space(self, writer: str) -> SpaceRef | None: ...


def _commit_state(error: Exception) -> str | None:
    if isinstance(error, StorageError) and error.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN:
        state = error.details.get("commitState")
        return str(state) if state is not None else "unknown"
    return None


@contextmanager
def _after_private_approval() -> Iterator[None]:
    """Errors after the local approval cannot prove that no device record exists."""

    try:
        yield
    except Exception as error:
        raise StorageError(
            ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
            {"commitState": _commit_state(error) or "unknown"},
        ) from error


@contextmanager
def _after_device_append() -> Iterator[None]:
    """Errors after the replicated device record has been appended are saved."""

    try:
        yield
    except Exception as error:
        raise StorageError(
            ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
            {"commitState": "saved"},
        ) from error


class OwnerDeviceRecords:
    """Persist independent, create-only device operations for one bound owner.

    The application supplies both authorization checks. The write guard binds
    the exact target, key, state and generation to an authenticated operation
    and pins the serving identity until the write completes. The history
    verifier checks owner approval and completeness, including known revocations,
    on every projection. A device signature and a storage author cannot make
    either decision.
    """

    def __init__(
        self, store: DeviceRecordStore, identity: CellIdentity, *, spaces: OwnerSpaces,
        authorize_write: Callable[[DeviceEvent], AbstractContextManager[CellIdentity]],
        verify_history: Callable[[CellIdentity, frozenset[DeviceEvent]], bool],
    ) -> None:
        reason = user_identity_error(identity.authority, {"user.issuer": identity.issuer}, identity)
        if reason or not identity.authority.startswith("user:u."):
            raise CellError(reason or "authority-unbound", "a committed User Cell identity is required")
        self._identity = identity
        self._store = store
        self._spaces = spaces
        self._authorize_write = authorize_write
        self._verify_history = verify_history
        cell_id = subject_cell_id("user", identity.authority.removeprefix("user:"))
        self._prefix = f"user-device.{cell_id}."

    def _name(self, event: DeviceEvent) -> str:
        digest = hashlib.sha256(event.signature.encode("ascii")).hexdigest()
        return f"{self._prefix}{event.device}.{digest}.json"

    def _event(self, name: str, snapshot: OwnerFileSnapshot) -> DeviceEvent:
        if snapshot.recorded_authors != (self._identity.writer,) or snapshot.modified_by != self._identity.writer:
            raise CellError("author-mismatch", "device record has an untrusted writer")
        try:
            wire = json.loads(snapshot.content)
        except ValueError as error:
            raise CellError("device-record-invalid", "device record is invalid JSON") from error
        event = DeviceEvent.read(self._identity, wire)
        if snapshot.path != name or self._name(event) != name:
            raise CellError("path-mismatch", "device record has changed path or content")
        return event

    def registry(self, *, pairing=None) -> DeviceRegistry:
        """Project one union of eligible homes, refusing incomplete or unauthorized history."""
        events: set[DeviceEvent] = set()
        homes = self._spaces.home_spaces(self._identity.writer)
        for home in homes:
            for name, snapshot in self._store.files(home.space_id, self._prefix):
                events.add(self._event(name, snapshot))
        if homes != self._spaces.home_spaces(self._identity.writer):
            raise CellError("space-mismatch", "owner-home membership changed during the read")
        if self._verify_history(self._identity, frozenset(events)) is not True:
            raise CellError("not-authority", "owner device history could not be verified")
        if pairing is not None and (
            not pairing.confirmation or pairing.authority != self._identity.authority
            or pairing.issuer != self._identity.issuer or not events.issuperset(pairing.events)
        ):
            raise CellError("not-authority", "device history does not include the confirmed pairing origin")
        return DeviceRegistry(self._identity, events, pairing=pairing)

    def append(self, wire: object) -> bool:
        """Commit once to the lowest eligible home. Validate an existing copy on retry."""
        event = DeviceEvent.read(self._identity, wire)
        with self._authorize_write(event) as actor:
            if actor != self._identity or self._store.author != actor.writer:
                raise CellError("not-authority", "device write requires the bound local owner")
            home = self._spaces.private_space(actor.writer)
            if home is None:
                raise CellError("space-mismatch", "owner-home is unavailable")
            name = self._name(event)
            content = json.dumps(event.wire(), sort_keys=True, separators=(",", ":"))
            existing = self._store.create_or_read(home.space_id, name, content)
            if existing is None:
                return True
            for snapshot in existing:
                if self._event(name, snapshot) != event:
                    raise CellError("device-record-invalid", "a different device record exists")
            return False


class ApprovalFiles(Protocol):
    def files(self) -> Iterable[tuple[str, bytes]]: ...
    def create(self, name: str, content: bytes) -> None: ...


class OwnerDeviceApprovals:
    """Corroborate private owner approvals against replicated device history.

    A write requires the current login. An accepted operation, including a
    revocation, remains part of the same bound owner's history after relogin.
    """

    def __init__(
        self, identity: CellIdentity, local: ApprovalFiles, replicated: DeviceRecordStore, spaces: OwnerSpaces,
        *, paired_events: Iterable[DeviceEvent] = (),
    ) -> None:
        if replicated.author != identity.writer:
            raise CellError("author-mismatch", "owner writer is unavailable")
        self.identity = identity
        self._local = local
        self._paired_events = frozenset(paired_events)
        self._replicated = replicated
        self._spaces = spaces

    @staticmethod
    def _name(event: DeviceEvent) -> str:
        return hashlib.sha256(event.signature.encode("ascii")).hexdigest() + ".json"

    def events(self) -> frozenset[DeviceEvent]:
        approved = set()
        for name, data in self._local.files():
            operation = json.loads(data)
            if not isinstance(operation, dict) or set(operation) != {"loginGeneration", "event"}:
                raise CellError("device-history-invalid", "invalid local approval record")
            if type(operation["loginGeneration"]) is not int or operation["loginGeneration"] < 1:
                raise CellError("device-history-invalid", "invalid local approval generation")
            try:
                event = DeviceEvent.read(self.identity, operation["event"])
            except (CellError, ValueError, TypeError) as error:
                raise CellError("device-history-invalid", "local approval has an invalid signed event") from error
            if name != self._name(event):
                raise CellError("device-history-invalid", "invalid local approval identity")
            approved.add(event)
        return frozenset(approved)

    def records(self, event: DeviceEvent | None = None) -> OwnerDeviceRecords:
        local = self.events()
        approved = local | self._paired_events

        def authorize(target: DeviceEvent) -> AbstractContextManager[CellIdentity]:
            if target != event or target not in local:
                raise CellError("not-authority", "exact device operation has no local approval")
            return nullcontext(self.identity)

        return OwnerDeviceRecords(
            self._replicated, self.identity, spaces=self._spaces, authorize_write=authorize,
            verify_history=lambda actor, events: actor == self.identity and events == approved,
        )

    def register(self, event: DeviceEvent, login_generation: int) -> DeviceRegistry:
        operation = {"loginGeneration": login_generation, "event": event.wire()}
        self._local.create(self._name(event), json.dumps(operation, sort_keys=True).encode())
        with _after_private_approval():
            records = self.records(event)
            records.append(event.wire())
        with _after_device_append():
            return records.registry()
