"""Persistence and evaluation of the local, explicitly installed admission description."""

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from typing import Protocol, runtime_checkable

from pycrdt import Doc

from mobe.core.edge.adapters.storage.replicated_spaces.membership.policy import read_member_rows
from mobe.core.edge.adapters.storage.replicated_spaces.membership.staged import decode_vector
from mobe.core.runtime.ports import (
    SpaceAdmissionSnapshot,
    SpaceMember,
    SpaceMembersSnapshot,
    SpaceProtectedDocument,
    SpaceProtectedSection,
)


@runtime_checkable
class AdmissionState(Protocol):
    """Per-space backing for the whole replacement, outside replicated documents."""

    def load_admission(self) -> bytes | None: ...

    def replace_admission(self, value: bytes) -> None: ...


@dataclass(frozen=True, slots=True)
class RemoteCandidate:
    space_id: str
    doc_id: str
    update: bytes
    expected_vector: bytes
    supplier: str
    policy_version: int
    policy_digest: str


class RemoteWriterVerifier(Protocol):
    """Resolve an independently verified writer for the entire exact candidate.

    This must be a bounded local lookup, not a network call or a lookup of a
    frame's claimed author. A merged update without single-writer evidence is
    unresolved. The legacy transport does not supply this capability.
    """

    def __call__(self, candidate: RemoteCandidate) -> str | None: ...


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
    payload = asdict(value)
    if not value.documents:
        del payload["documents"]
    if not value.sections:
        del payload["sections"]
    return _canonical({"schema": 1, "snapshot": payload, "digest": value.digest})


class InvalidAdmissionRecord(ValueError):
    """A persisted space admission record could not be decoded."""


def load_snapshot(store: object, space_id: str) -> SpaceAdmissionSnapshot | None:
    if not isinstance(store, AdmissionState):
        return None
    raw = store.load_admission()
    if raw is None:
        return None
    try:
        return decode_snapshot(raw, space_id)
    except (TypeError, ValueError) as error:
        raise InvalidAdmissionRecord(str(error)) from error


def decode_snapshot(raw: bytes, space_id: str) -> SpaceAdmissionSnapshot:
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"schema", "snapshot", "digest"} or type(data["schema"]) is not int or data["schema"] != 1:
        raise ValueError("invalid local admission record")
    payload = data["snapshot"]
    if not isinstance(payload, dict):
        raise ValueError("invalid admission snapshot payload")
    documents = payload.get("documents", [])
    sections = payload.get("sections", [])
    if not isinstance(documents, list) or not isinstance(sections, list):
        raise ValueError("invalid protected binding table")
    snapshot = SpaceAdmissionSnapshot(**{
        **payload,
        "documents": tuple(SpaceProtectedDocument(**rule) for rule in documents),
        "sections": tuple(SpaceProtectedSection(**rule) for rule in sections),
    })
    if snapshot.space_id != space_id or snapshot.digest != data["digest"]:
        raise ValueError("local admission record does not match the space or digest")
    return snapshot


def write_refusal(snapshot: SpaceAdmissionSnapshot, members: SpaceMembersSnapshot, author: str) -> str | None:
    if snapshot.owner != members.owner or snapshot.member_revision != members.revision:
        return "unavailable"
    if dict(snapshot.members).get(author) != "rw":
        return "not-a-member"
    return None
