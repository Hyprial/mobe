"""Owner-admitted signed device operations and their durable projection."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
import hashlib
import json
from typing import Protocol

from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.ports import CellIdentity, SpaceRef
from mobe.core.runtime.ports.interface import OwnerFileSnapshot
from mobe.kernel import subject_cell_id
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
