"""A signed origin explicitly pinned by the owner of a bound User Cell."""

from collections.abc import Iterable
from dataclasses import dataclass, replace
import json

from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.ports import CellIdentity
from mobe.core.runtime.ports.interface import HandoffError
from mobe.kernel import is_device_id_segment, is_user_id_segment

from ..impl import proofs
from ..impl.devices import DeviceEvent, DeviceRegistry, _canonical_bytes, _decode_bytes
from ..impl.document import user_identity_error
from ..impl.journal import Store


_PURPOSE = "mobe-user-cell-pairing-v1"
_CONFIRM_PURPOSE = "mobe-user-cell-pairing-confirm-v1"
_FIELDS = {"purpose", "authority", "issuer", "initialDevice", "roster", "proof"}


def _order(event: DeviceEvent) -> tuple:
    return event.device, event.generation, event.key_id, event.state, event.signature


def _header(authority, issuer, initial_device, events):
    return {
        "purpose": _PURPOSE, "authority": authority, "issuer": issuer,
        "initialDevice": initial_device, "roster": [event.wire() for event in events],
    }


@dataclass(frozen=True, slots=True)
class DevicePairing:
    """Immutable origin. Its roster witnesses the initial configuration only."""

    authority: str
    issuer: str
    initial_device: str
    initial_key_id: str
    events: tuple[DeviceEvent, ...]
    signature: str
    confirmation: str | None = None

    def _proof(self, signature):
        return {"device": self.initial_device, "keyId": self.initial_key_id, "signature": signature}

    def _origin(self):
        header = _header(self.authority, self.issuer, self.initial_device, self.events)
        return {**header, "proof": self._proof(self.signature)}

    def wire(self) -> dict:
        origin = self._origin()
        if self.confirmation is not None:
            origin["confirmation"] = self._proof(self.confirmation)
        return origin

    @property
    def fingerprint(self) -> str:
        return proofs.digest(self._origin())

    def _confirmation_header(self):
        return {"purpose": _CONFIRM_PURPOSE, "fingerprint": self.fingerprint}

    @classmethod
    def propose(
        cls, identity: CellIdentity, initial_device: str, keys: tuple[str, str, str],
        events: Iterable[DeviceEvent],
    ) -> "DevicePairing":
        """Sign an origin for owner inspection. Does not admit or persist it."""
        roster = tuple(sorted(events, key=_order))
        header = _header(identity.authority, identity.issuer, initial_device, roster)
        try:
            proof = proofs.sign(DeviceRegistry(identity, roster), initial_device, keys, header)
        except (HandoffError, TypeError, ValueError) as error:
            raise CellError("pairing-proof-invalid", "initial device key is not active in the roster") from error
        return cls._verified(identity, {**header, "proof": proof})

    @classmethod
    def read(cls, identity: CellIdentity, wire: object, expected_fingerprint: str) -> "DevicePairing":
        """Authenticate the supplied origin against the independently confirmed fingerprint."""
        record = cls._verified(identity, wire)
        if not isinstance(expected_fingerprint, str) or record.fingerprint != expected_fingerprint:
            raise CellError("pairing-fingerprint-mismatch", "the pairing fingerprint does not match")
        return record

    @classmethod
    def _verified(cls, identity, wire):
        if (not isinstance(wire, dict) or set(wire) not in (_FIELDS, _FIELDS | {"confirmation"})
                or wire["purpose"] != _PURPOSE):
            raise CellError("pairing-invalid", "invalid pairing fields or purpose")
        reason = user_identity_error(wire["authority"], {"user.issuer": wire["issuer"]}, identity)
        if (reason or wire["issuer"] != identity.issuer or not identity.authority.startswith("user:")
                or not is_user_id_segment(identity.authority.removeprefix("user:"))):
            raise CellError(reason or "subject-mismatch", "pairing requires this bound issuer and subject")
        initial, proof = wire["initialDevice"], wire["proof"]
        if (
            not isinstance(initial, str) or not is_device_id_segment(initial)
            or not isinstance(proof, dict) or set(proof) != {"device", "keyId", "signature"}
            or proof["device"] != initial or not isinstance(proof["keyId"], str)
            or not isinstance(wire["roster"], list)
        ):
            raise CellError("pairing-invalid", "invalid initial device, roster or proof")
        try:
            _canonical_bytes(wire)
            _decode_bytes(proof["signature"], 64)
        except ValueError as error:
            raise CellError("pairing-invalid", "pairing encoding is invalid") from error
        roster = tuple(DeviceEvent.read(identity, event) for event in wire["roster"])
        if tuple(sorted(set(roster), key=_order)) != roster:
            raise CellError("pairing-invalid", "pairing roster must be unique and canonically ordered")
        registry = DeviceRegistry(identity, roster)
        if any(registry.state(event.device) == "conflict" for event in roster):
            raise CellError("pairing-invalid", "initial roster has conflicting device keys")
        header = _header(identity.authority, identity.issuer, initial, roster)
        try:
            proofs.verify(registry, initial, proof, header)
        except HandoffError as error:
            raise CellError("pairing-proof-invalid", "pairing does not carry the initial device proof") from error
        record = cls(identity.authority, identity.issuer, initial, proof["keyId"], roster, proof["signature"])
        if "confirmation" not in wire:
            return record
        confirmation = wire["confirmation"]
        if (not isinstance(confirmation, dict) or set(confirmation) != set(proof)
                or confirmation["keyId"] != record.initial_key_id or confirmation["device"] != initial):
            raise CellError("pairing-proof-invalid", "invalid initial device confirmation")
        try:
            _decode_bytes(confirmation["signature"], 64)
            proofs.verify(registry, initial, confirmation, record._confirmation_header())
        except (ValueError, HandoffError) as error:
            raise CellError("pairing-proof-invalid", "invalid initial device confirmation") from error
        return replace(record, confirmation=confirmation["signature"])


class DevicePairingPins:
    """Pin one origin per home; opening a home never confirms a candidate."""

    tables = ("owner_pairing",)

    def __init__(self, store: Store, identity: CellIdentity):
        self._store = store
        self._identity = identity

    def _read(self, rows) -> DevicePairing | None:
        row = rows.get("owner_pairing", 1)
        if row is None:
            return None
        fingerprint, content = row
        try:
            wire = json.loads(content)
        except (TypeError, ValueError) as error:
            raise CellError("pairing-invalid", "the saved pairing is unreadable") from error
        record = DevicePairing.read(self._identity, wire, fingerprint)
        if record.confirmation is None:
            raise CellError("pairing-unconfirmed", "stored pairing lacks the initial device confirmation")
        return record

    def current(self) -> DevicePairing | None:
        with self._store.transaction(write=False) as rows:
            return self._read(rows)

    def _pin(self, record: DevicePairing) -> DevicePairing:
        try:
            encoded = _canonical_bytes(record.wire()).decode()
        except ValueError as error:
            raise CellError("pairing-invalid", "the confirmed pairing exceeds its encoding limit") from error
        with self._store.transaction() as rows:
            previous = self._read(rows)
            if previous is None:
                rows.put("owner_pairing", 1, record.fingerprint, encoded)
            elif previous != record:
                raise CellError("pairing-conflict", "this home already pins a different pairing origin")
        return record

    def confirm(
        self, wire: object, expected_fingerprint: str, *, local_device: str, keys: tuple[str, str, str],
    ) -> DevicePairing:
        record = DevicePairing.read(self._identity, wire, expected_fingerprint)
        if record.confirmation is not None:
            raise CellError("pairing-invalid", "confirmation expects the original proposal")
        if (record.initial_device, record.initial_key_id) != (local_device, keys[0]):
            raise CellError("pairing-not-initial-device", "only the designated initial device can confirm")
        registry = DeviceRegistry(self._identity, record.events)
        try:
            proof = proofs.sign(registry, local_device, keys, record._confirmation_header())
        except (TypeError, ValueError, HandoffError) as error:
            raise CellError("pairing-proof-invalid", "the initial device key cannot confirm this pairing") from error
        return self._pin(replace(record, confirmation=proof["signature"]))

    def join(self, wire: object, expected_fingerprint: str) -> DevicePairing:
        record = DevicePairing.read(self._identity, wire, expected_fingerprint)
        if record.confirmation is None:
            raise CellError("pairing-unconfirmed", "joining requires the initial device confirmation")
        return self._pin(record)
