"""``ConversationBodies``: the delivery ``BodyResolver`` over conversation records.

Decision notes (phase A, S6; plan §1.1, §2.0 "Body hydration"):

- Delivery calls ``resolve(BodyRef)`` for a dropped row while it hydrates
  ``message.read_body`` and ``conversations.history``.  The ref is the
  ``RecordRef`` the recorder granted, so the resolver reads exactly one
  block file of one space and returns the recorded body bytes.
- A body is returned only when the entry is unredacted and both the entry's
  ``payloadSha256`` and the bytes' own digest equal the grant's digest;
  anything else answers None and delivery keeps the residue (its existing
  ``MESSAGE_BODY_UNAVAILABLE``).  Delivery checks the digest again.
- It never raises and never writes; with OrgFS unreachable a dropped body is
  unavailable until OrgFS returns.
"""

from __future__ import annotations

import hashlib

from mobe.core.domain.messaging.conversations.record.contracts import RecordRef
from mobe.core.domain.messaging.conversations.record.blocks import BlockStore
from mobe.core.domain.messaging.delivery.ports import BodyRef


class ConversationBodies:
    """Resolves dropped delivery bodies from conversation records."""

    def __init__(self, blocks: BlockStore) -> None:
        self._blocks = blocks

    def resolve(self, ref: BodyRef) -> bytes | None:
        record = RecordRef.parse(ref.ref)
        if record is None:
            return None
        entry = self._blocks.read(record)
        if entry is None or entry.redacted:
            return None
        if entry.payload_sha256 != ref.payload_sha256:
            return None
        if hashlib.sha256(entry.body).hexdigest() != ref.payload_sha256:
            return None
        return entry.body


__all__ = ["ConversationBodies"]
