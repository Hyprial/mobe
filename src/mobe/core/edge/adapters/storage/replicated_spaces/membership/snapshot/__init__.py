"""The member rows and revision of a committed space."""

from dataclasses import asdict
from hashlib import sha256
import json

from pycrdt import Doc

from mobe.core.edge.adapters.storage.replicated_spaces.membership.policy import read_member_rows
from mobe.core.edge.adapters.storage.replicated_spaces.membership.staged import decode_vector
from mobe.core.runtime.ports import SpaceMember, SpaceMembersSnapshot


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
