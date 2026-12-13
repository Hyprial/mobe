"""Trace a receiving handoff to the key in the owner-confirmed pairing."""

from mobe.core.domain.cells.model import CellError
from mobe.core.runtime.ports.interface import HandoffError

from ..impl.devices import DeviceEvent, DeviceRegistry
from ..impl.proofs import digest, sign, verify
from ..impl.selection import ReceivingDevice

_PURPOSE = "mobe-user-delivery-paired-handoff-v1"
_LEGACY = "mobe-user-delivery-handoff-v1"


def _header(header, fingerprint, key_id, previous):
    return {**header, "purpose": _PURPOSE, "pairing": fingerprint, "successorKeyId": key_id,
            "previous": digest(previous[-1]) if previous else fingerprint}


def release_origin(registry, keys, header, successor_key, previous):
    pairing = registry.pairing
    signed = _header(header, pairing.fingerprint, successor_key, previous)
    return {"fingerprint": pairing.fingerprint, "successorKeyId": successor_key, "previous": previous,
            "proof": sign(registry, header["from"]["device"], keys, signed)}


def _legacy_key(identity, pairing, device):
    event = DeviceRegistry(identity, pairing.events).active_event(device)
    if event is None:
        raise HandoffError("old handoff destination has no key in the confirmed initial roster")
    return event.key_id


def verify_predecessors(registry, cell_id, previous, source, source_key):
    pairing = registry.pairing
    if not isinstance(previous, list) or len(previous) != source.epoch - 1:
        raise HandoffError("incomplete receiving handoff history")
    key_id, last_policy, previous_digest, revision = pairing.initial_key_id, None, pairing.fingerprint, 0
    for epoch, link in enumerate(previous, start=1):
        try:
            header = link["header"]
            signer = DeviceEvent.read(registry.identity, link["signer"])
            old, new = ReceivingDevice(**header["from"]), ReceivingDevice(**header["to"])
            if (old.epoch != epoch or new.epoch != epoch + 1 or signer.key_id != key_id or signer.device != old.device
                    or (old != last_policy if last_policy is not None else old.device != pairing.initial_device)
                    or header["issuer"] != pairing.issuer or header["authority"] != pairing.authority
                    or header["cell"] != cell_id or type(header["revision"]) is not int or header["revision"] <= revision):
                raise HandoffError("handoff history does not match the preceding device and cell")
            verify(DeviceRegistry(registry.identity, (signer,)), old.device, link["proof"], header)
            if epoch == 1 and header["purpose"] == _LEGACY:
                key_id = _legacy_key(registry.identity, pairing, new.device)
            else:
                if (header["purpose"] != _PURPOSE or header["pairing"] != pairing.fingerprint
                        or header["previous"] != previous_digest):
                    raise HandoffError("handoff history does not start at the confirmed pairing")
                key_id = header["successorKeyId"]
            last_policy, previous_digest, revision = new, digest(link), header["revision"]
        except (KeyError, TypeError, ValueError, CellError) as error:
            raise HandoffError("invalid receiving handoff history") from error
    if (key_id != source_key or (source != last_policy if last_policy is not None else source.device != pairing.initial_device)):
        raise HandoffError("previous handoff does not authorize this source device and key")
    return revision


def accepted_lineage(registry, journal, header, handoff, old, new, local_key_id):
    pairing = registry.pairing
    if not local_key_id or not registry.signing_key(new.device, local_key_id):
        raise HandoffError("the successor key is not active in the approved roster")
    source_event = registry.active_event(old.device)
    if "origin" in handoff:
        origin = handoff["origin"]
        if (not isinstance(origin, dict) or set(origin) != {"fingerprint", "successorKeyId", "previous", "proof"}
                or origin["fingerprint"] != pairing.fingerprint or origin["successorKeyId"] != local_key_id):
            raise HandoffError("the handoff belongs to another pairing or successor key")
        previous = origin["previous"]
        revision = verify_predecessors(registry, header["cell"], previous, old, source_event.key_id)
        if header["revision"] <= revision:
            raise HandoffError("receiving handoff history has a stale cell revision")
        signed = _header(header, pairing.fingerprint, local_key_id, previous)
        proof = origin["proof"]
        verify(registry, old.device, proof, signed)
    else:
        if (old.epoch != 1 or old.device != pairing.initial_device or source_event.key_id != pairing.initial_key_id
                or local_key_id != _legacy_key(registry.identity, pairing, new.device)
                or not journal.holds_local_copy(new.document(), local_key_id, accepting=False)):
            raise HandoffError("the old handoff cannot establish this receiver's pairing and original key")
        previous, signed, proof = [], header, handoff["proof"]
    return [*previous, {"header": signed, "signer": source_event.wire(), "proof": proof}]
