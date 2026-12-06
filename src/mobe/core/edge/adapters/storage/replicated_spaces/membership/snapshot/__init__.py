"""Persistence and evaluation of the local, explicitly installed admission description."""

from dataclasses import asdict
from hashlib import sha256
import json
from typing import Protocol, runtime_checkable

from pycrdt import Doc

from mobe.core.edge.adapters.storage.replicated_spaces.membership.policy import read_member_rows
from mobe.core.edge.adapters.storage.replicated_spaces.membership.staged import decode_vector
from mobe.core.runtime.ports import SpaceAdmissionSnapshot, SpaceMember, SpaceMembersSnapshot


@runtime_checkable
class AdmissionState(Protocol):
    """Per-space backing for the whole replacement, outside replicated documents."""

    def load_admission(self) -> bytes | None: ...

    def replace_admission(self, value: bytes) -> None: ...


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def member_snapshot(space_id: str, owner: str, meta: Doc) -> SpaceMembersSnapshot:
    rows = tuple(
        SpaceMember(principal, row.mode, row.added_by, row.added_at, row.removed_at)
        for principal, row in sorted(read_member_rows(meta).items())
    )
    vector = sorted(decode_vector(meta.get_state()).items())
    revision = sha256(_canonical((space_id, owner, vector, tuple(map(asdict, rows))))).hexdigest()
    return SpaceMembersSnapshot(space_id, owner, revision, rows)


def encode_snapshot(value: SpaceAdmissionSnapshot) -> bytes:
    return _canonical({"schema": 1, "snapshot": asdict(value), "digest": value.digest})


def load_snapshot(store: object, space_id: str) -> SpaceAdmissionSnapshot | None:
    if not isinstance(store, AdmissionState):
        return None
    raw = store.load_admission()
    if raw is None:
        return None
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"schema", "snapshot", "digest"} or data["schema"] != 1:
        raise ValueError("invalid local admission record")
    snapshot = SpaceAdmissionSnapshot(**data["snapshot"])
    if snapshot.space_id != space_id or snapshot.digest != data["digest"]:
        raise ValueError("local admission record does not match the space or digest")
    return snapshot
