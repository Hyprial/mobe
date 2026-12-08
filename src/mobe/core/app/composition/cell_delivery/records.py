"""Owner-admitted signed device history in owner-only OrgFS homes."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
import hashlib
import json

from mobe.core.app.composition.cells.spaces import CellSpaces
from mobe.core.domain.cells.kinds.user.interface import DeviceEvent, DeviceRegistry, user_identity_error
from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.ports import CellIdentity
from mobe.core.edge.adapters.storage.replicated_spaces.interface import OrgFs, OrgFsError
from mobe.kernel import subject_cell_id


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
        self, fs: OrgFs, identity: CellIdentity, *,
        authorize_write: Callable[[DeviceEvent], AbstractContextManager[CellIdentity]],
        verify_history: Callable[[CellIdentity, frozenset[DeviceEvent]], bool],
    ) -> None:
        reason = user_identity_error(identity.authority, {"user.issuer": identity.issuer}, identity)
        if reason or not identity.authority.startswith("user:u."):
            raise CellError(reason or "authority-unbound", "a committed User Cell identity is required")
        self._identity = identity
        self._fs = fs
        self._spaces = CellSpaces(fs)
        self._authorize_write = authorize_write
        self._verify_history = verify_history
        cell_id = subject_cell_id("user", identity.authority.removeprefix("user:"))
        self._prefix = f"user-device.{cell_id}."

    def _name(self, event: DeviceEvent) -> str:
        digest = hashlib.sha256(event.signature.encode("ascii")).hexdigest()
        return f"{self._prefix}{event.device}.{digest}.json"

    def _read(self, space_id: str, node_id: str, name: str) -> DeviceEvent:
        snapshot = self._fs.read_text_snapshot(space_id, f"id:{node_id}", include_recorded_authors=True)
        if snapshot.recorded_authors != (self._identity.writer,) or snapshot.node.modified_by != self._identity.writer:
            raise CellError("author-mismatch", "device record has an untrusted writer")
        try:
            wire = json.loads(snapshot.content)
        except ValueError as error:
            raise CellError("device-record-invalid", "device record is invalid JSON") from error
        event = DeviceEvent.read(self._identity, wire)
        if snapshot.node.path != name or self._name(event) != name:
            raise CellError("path-mismatch", "device record has changed path or content")
        return event

    def registry(self) -> DeviceRegistry:
        """Project one union of eligible homes, refusing incomplete or unauthorized history."""
        events: set[DeviceEvent] = set()
        homes = self._spaces.home_spaces(self._identity.writer)
        for home in homes:
            for node in self._fs.listdir(home.space_id, ""):
                if node.name.startswith(self._prefix):
                    events.add(self._read(home.space_id, node.node_id, node.name))
        if homes != self._spaces.home_spaces(self._identity.writer):
            raise CellError("space-mismatch", "owner-home membership changed during the read")
        if self._verify_history(self._identity, frozenset(events)) is not True:
            raise CellError("not-authority", "owner device history could not be verified")
        return DeviceRegistry(self._identity, events)

    def append(self, wire: object) -> bool:
        """Commit once to the lowest eligible home. Validate an existing copy on retry."""
        event = DeviceEvent.read(self._identity, wire)
        with self._authorize_write(event) as actor:
            if actor != self._identity or getattr(self._fs, "author", None) != actor.writer:
                raise CellError("not-authority", "device write requires the bound local owner")
            home = self._spaces.private_space(actor.writer)
            if home is None:
                raise CellError("space-mismatch", "owner-home is unavailable")
            name = self._name(event)
            content = json.dumps(event.wire(), sort_keys=True, separators=(",", ":"))
            try:
                self._fs.write_text(home.space_id, name, content, create_only=True)
                return True
            except OrgFsError as error:
                if error.code not in {"stale-write", "ambiguous-path"}:
                    raise
                copies = self._fs.resolve(home.space_id, name)
                if not copies:
                    raise
                for copy in copies:
                    if self._read(home.space_id, copy.node_id, name) != event:
                        raise CellError("device-record-invalid", "a different device record exists")
                return False
