"""User Cell admission, fencing and transfer rules over atomic rows."""

import hashlib
import json
from contextlib import AbstractContextManager
from typing import Protocol

from mobe.core.runtime.ports.interface import FencedBeforeAdmission, HandoffError


class Rows(Protocol):
    def get(self, table: str, key: str | int) -> tuple | None: ...
    def put(self, table: str, key: str | int, *values) -> None: ...
    def items(self, table: str) -> list[tuple]: ...


class Store(Protocol):
    def transaction(self, *, write: bool = True) -> AbstractContextManager[Rows]: ...


def _wire(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


class HandoffJournal:
    tables = ("identity", "bootstrap_vote", "receiver", "receipts", "local_copy", "receiving_origin", "release_origin")

    def __init__(self, store: Store, authority: str, issuer: str, device: str):
        self.store = store
        scope = _wire([authority, issuer, device])
        with store.transaction() as rows:
            existing = rows.get("identity", 1)
            if existing is None:
                rows.put("identity", 1, scope)
            elif existing != (scope,):
                raise HandoffError("receiver journal identity mismatch")

    def vote(self, proposal: str, *, evidence: str | None = None, resume: bool = False):
        """The policy vote is immutable. Slot two records the last pairing-bound ballot for crash recovery."""
        with self.store.transaction() as rows:
            existing = rows.get("bootstrap_vote", 1)
            if resume:
                if not evidence or existing != (proposal,) or rows.get("bootstrap_vote", 2) != (evidence,):
                    raise HandoffError("cannot recover an initial selection without its original local vote")
                if rows.get("receiver", 1) is not None or rows.get("local_copy", 1) is not None:
                    raise HandoffError("cannot replace an installed or fenced receiver")
                return
            if evidence and (rows.get("receiver", 1) is not None or rows.get("local_copy", 1) is not None):
                raise HandoffError("receiver history already exists")
            if existing is None:
                rows.put("bootstrap_vote", 1, proposal)
            elif existing != (proposal,):
                raise HandoffError(
                    "device has already approved a different initial selection"
                )
            if evidence:
                rows.put("bootstrap_vote", 2, evidence)

    @staticmethod
    def _receiver(rows, policy):
        current = rows.get("receiver", 1)
        if current is None and policy["epoch"] == 1:
            current = (_wire(policy), None)
            rows.put("receiver", 1, *current)
        return current

    def holds_local_copy(self, policy, key_id, *, pairing_fingerprint=None, accepting=True):
        wire = _wire(policy)
        with self.store.transaction(write=False) as rows:
            return (
                rows.get("local_copy", 1) == (wire, key_id)
                and (not accepting or rows.get("receiver", 1) == (wire, None))
                and (pairing_fingerprint is None
                     or (rows.get("receiving_origin", 1) or ())[:3] == (wire, key_id, pairing_fingerprint))
            )

    def receiving_lineage(self, policy, key_id, fingerprint):
        with self.store.transaction(write=False) as rows:
            origin = rows.get("receiving_origin", 1)
            if not origin or origin[:3] != (_wire(policy), key_id, fingerprint):
                raise HandoffError("missing original receiving handoff history")
            return json.loads(origin[3])

    def permits_local_copy(self, policy, key_id):
        return self.holds_local_copy(policy, key_id)

    def admit(self, policy, operation, fingerprint, *, local_key_id=None):
        with self.store.transaction() as rows:
            receipt = rows.get("receipts", operation)
            if receipt is not None:
                if receipt[0] != fingerprint:
                    raise HandoffError("operation content conflict")
                return False
            if local_key_id is not None:
                wire = _wire(policy)
                if (rows.get("local_copy", 1) != (wire, local_key_id)
                        or rows.get("receiver", 1) != (wire, None)):
                    raise FencedBeforeAdmission("local copy selection is not accepting operations")
            current = self._receiver(rows, policy)
            if current and current[0] == _wire(policy) and current[1] is not None:
                raise FencedBeforeAdmission("original receiver fenced before admission")
            if current != (_wire(policy), None):
                raise HandoffError("device is not accepting new operations")
            rows.put("receipts", operation, fingerprint, None)
            return True

    def settle(self, operation, fingerprint, reply):
        encoded = _wire(reply)
        with self.store.transaction() as rows:
            receipt = rows.get("receipts", operation)
            if receipt not in ((fingerprint, None), (fingerprint, encoded)):
                raise HandoffError("receipt does not match the original operation")
            rows.put("receipts", operation, fingerprint, encoded)

    def receipt(self, operation, fingerprint, *, original=None):
        with self.store.transaction(write=False) as rows:
            receipt = rows.get("receipts", operation)
            if receipt is None:
                current = rows.get("receiver", 1)
                if (
                    original is not None
                    and current
                    and current[0] == _wire(original)
                    and current[1] is not None
                ):
                    raise FencedBeforeAdmission(
                        "original receiver fenced before admission"
                    )
                raise HandoffError("unknown operation")
            if receipt[0] != fingerprint:
                raise HandoffError("operation content conflict")
            return json.loads(receipt[1]) if receipt[1] is not None else None

    def release(self, policy, successor, *, pairing_fingerprint=None, successor_key_id=None):
        with self.store.transaction() as rows:
            current = self._receiver(rows, policy)
            source, target = _wire(policy), _wire(successor)
            if current not in ((source, None), (source, target)):
                raise HandoffError("stale or conflicting handoff")
            if pairing_fingerprint is not None:
                issued = (source, target, pairing_fingerprint, successor_key_id)
                if current[1] is not None and rows.get("release_origin", 1) != issued:
                    raise HandoffError("the original release did not admit this pairing and successor key")
                rows.put("release_origin", 1, *issued)
            rows.put("receiver", 1, source, target)
            receipts = rows.items("receipts")
            if all(reply is not None for _, _, reply in receipts):
                return [list(row) for row in receipts]
        raise HandoffError("waiting for original operation receipts")

    def install(self, policy, receipts, *, local_key_id=None, pairing_fingerprint=None, lineage=()):
        with self.store.transaction() as rows:
            current = rows.get("receiver", 1)
            if local_key_id is not None:
                copy = rows.get("local_copy", 1)
                if pairing_fingerprint is not None and copy and copy[0] == _wire(policy) and copy[1] != local_key_id:
                    raise HandoffError("an installed receiving epoch cannot change its local key")
                rows.put("local_copy", 1, _wire(policy), local_key_id)
                if pairing_fingerprint is not None:
                    rows.put("receiving_origin", 1, _wire(policy), local_key_id, pairing_fingerprint, _wire(lineage))
            if current == (_wire(policy), None):
                return
            if current and (
                current[1] is None or json.loads(current[0])["epoch"] >= policy["epoch"]
            ):
                raise HandoffError("stale or conflicting activation")
            for operation, fingerprint, reply in receipts:
                existing = rows.get("receipts", operation)
                if existing is not None and existing != (fingerprint, reply):
                    raise HandoffError("conflicting receipt in handoff")
                rows.put("receipts", operation, fingerprint, reply)
            rows.put("receiver", 1, _wire(policy), None)


class OutboundAttempts:
    tables = ("attempts",)

    def __init__(self, store: Store, *, scope=None):
        self.store = store
        self._prefix = "" if scope is None else hashlib.sha256(_wire(scope).encode()).hexdigest() + ":"

    def _read(self, rows, operation, fingerprint, *, include_legacy=True):
        key = self._prefix + operation
        row = rows.get("attempts", key)
        legacy = False
        if row is None and self._prefix and include_legacy:
            row = rows.get("attempts", operation)
            legacy = row is not None
        if row is None:
            return key, None, None
        if row[0] != fingerprint:
            raise HandoffError("outgoing operation content conflict")
        return key, json.loads(row[1]), json.loads(row[2]) if row[2] is not None and not legacy else None

    def lookup(self, operation, fingerprint, *, include_legacy=True):
        """A legacy destination can be queried; its unscoped result needs signed confirmation."""
        with self.store.transaction(write=False) as rows:
            _, destination, reply = self._read(rows, operation, fingerprint, include_legacy=include_legacy)
            return destination, reply

    def reserve(self, operation, fingerprint, destination):
        with self.store.transaction() as rows:
            key, original, reply = self._read(rows, operation, fingerprint)
            if original is not None:
                return False, original, reply
            rows.put("attempts", key, fingerprint, _wire(destination), None)
            return True, destination, None

    def settle(self, operation, fingerprint, reply):
        with self.store.transaction() as rows:
            key, original, stored = self._read(rows, operation, fingerprint)
            if original is None:
                raise HandoffError("unknown outgoing operation")
            if stored is not None:
                return stored
            rows.put("attempts", key, fingerprint, _wire(original), _wire(reply))
            return reply
