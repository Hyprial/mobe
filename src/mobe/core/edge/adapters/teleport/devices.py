# Choices:
# - A device counts as the user's own only by a row of a roster that its authority device confirmed for this call.
#   Names and keys that a device reports about itself are never read.
# - offer() and accept() check again, so a key is never sealed to, or taken from, a device that was not just checked.
# - An unanswered roster is reported as unreachable, not as "not your device".
# - Error text and causes from below are dropped, because the request holds the content key.
"""Confirm the user's own devices and hand over the content key of one move."""

from __future__ import annotations

import base64
from collections.abc import Mapping
import hashlib
import json
import secrets
from typing import Any

from mobe.core.runtime.ports import TailnetError
from mobe.core.runtime.ports.interface import (
    DeviceRosters, MoveChannelBroken, MoveKeyPort, MoveRefusal, MoveRefused, OwnDevice, RosterReader,
)

from .channel import KEY_BYTES, EncryptedMoveChannel

_OFFER_FIELDS = {"v", "spaceId", "deviceId", "revision", "ciphertext"}
_MAX_OFFER_BYTES = 16_384
_KEY_SECONDS = 10.0


def _own_device(view: Mapping[str, Any], state: DeviceRosters, device_id: str) -> OwnDevice | None:
    rows = {row["deviceId"]: row for row in view["members"] if row["uid"] == state.uid}
    local, peer = rows.get(state.device_id), rows.get(device_id)
    if local is None or peer is None or state.uid is None:
        return None
    return OwnDevice(
        device_id=device_id, uid=state.uid,
        master_public=peer["masterPublic"], server_public=peer["serverPublic"],
        space_id=view["spaceId"], tailnet_id=view["tailnetId"],
        revision=view["revision"], tailnet_revision=view["tailnetRevision"],
        local_device_id=state.device_id,
        local_master_public=local["masterPublic"], local_server_public=local["serverPublic"],
    )


def _params(device: OwnDevice) -> dict[str, Any]:
    return {
        "tailnetId": device.tailnet_id, "spaceId": device.space_id,
        "revision": device.revision, "tailnetRevision": device.tailnet_revision,
        "peerDeviceId": device.device_id,
        "peerMasterPublic": device.master_public, "peerServerPublic": device.server_public,
        "selfMasterPublic": device.local_master_public, "selfServerPublic": device.local_server_public,
    }


def _binding(operation_id: str, uid: str, source: str, target: str, key: bytes) -> dict[str, str]:
    return {
        "senderUid": uid, "recipientUid": uid, "senderDeviceId": source, "recipientDeviceId": target,
        "messageId": operation_id, "conversationId": operation_id, "digest": hashlib.sha256(key).hexdigest(),
    }


def _read_offer(offer: bytes) -> dict[str, str]:
    try:
        frame = json.loads(offer) if len(offer) <= _MAX_OFFER_BYTES else None
    except (ValueError, RecursionError):
        frame = None
    if (
        not isinstance(frame, dict) or set(frame) != _OFFER_FIELDS or frame.pop("v") != 1
        or not all(isinstance(value, str) and value for value in frame.values())
    ):
        raise MoveChannelBroken
    return frame


class DeviceMoves:
    def __init__(self, rosters: RosterReader, keys: MoveKeyPort) -> None:
        self._rosters = rosters
        self._keys = keys

    def check(self, device_id: str) -> OwnDevice:
        return self._confirm(device_id, None)

    def _confirm(self, device_id: str, space_id: str | None) -> OwnDevice:
        state = self._rosters(space_id)
        if not state.uid:
            raise MoveRefused(MoveRefusal.NOT_SIGNED_IN)
        if device_id == state.device_id:
            raise MoveRefused(MoveRefusal.THIS_DEVICE)
        for view in state.views:
            device = _own_device(view, state, device_id)
            if device is not None:
                return device
        if not state.complete:
            raise MoveRefused(MoveRefusal.AUTHORITY_UNREACHABLE)
        if not state.in_organisation:
            raise MoveRefused(MoveRefusal.NO_ORGANISATION)
        raise MoveRefused(MoveRefusal.DEVICE_REMOVED if device_id in state.removed else MoveRefusal.NOT_YOUR_DEVICE)

    def offer(self, operation_id: str, device_id: str) -> tuple[bytes, EncryptedMoveChannel]:
        target = self.check(device_id)
        key = secrets.token_bytes(KEY_BYTES)
        params = _params(target) | {
            "binding": _binding(operation_id, target.uid, target.local_device_id, device_id, key),
            "payload": base64.urlsafe_b64encode(key).rstrip(b"=").decode("ascii"),
        }
        try:
            ciphertext = self._keys.seal_move_key(params, deadline=_KEY_SECONDS)["ciphertext"]
        except TailnetError as error:
            refusal = _refusal(error) or MoveRefused(MoveRefusal.AUTHORITY_UNREACHABLE)
        else:
            offer = json.dumps({
                "v": 1, "spaceId": target.space_id, "deviceId": target.local_device_id,
                "revision": target.revision, "ciphertext": ciphertext,
            }, separators=(",", ":")).encode()
            return offer, EncryptedMoveChannel(key, operation_id, target, source=True)
        raise refusal

    def accept(self, operation_id: str, offer: bytes) -> EncryptedMoveChannel:
        frame = _read_offer(offer)
        source = self._confirm(frame["deviceId"], frame["spaceId"])
        failure: Exception = MoveChannelBroken()
        if frame["revision"] == source.revision:
            try:
                opened = self._keys.open_move_key(
                    _params(source) | {"ciphertext": frame["ciphertext"]}, deadline=_KEY_SECONDS,
                )
                key = base64.b64decode(opened["payload"] + "=", altchars=b"-_", validate=True)
                expected = _binding(operation_id, source.uid, source.device_id, source.local_device_id, key)
                if opened["binding"] == expected and len(key) == KEY_BYTES:
                    return EncryptedMoveChannel(key, operation_id, source, source=False)
            except TailnetError as error:
                failure = _refusal(error) or failure
            except (KeyError, TypeError, ValueError):
                pass
        raise failure


def _refusal(error: TailnetError) -> MoveRefused | None:
    return MoveRefused(MoveRefusal.UPGRADE_NEEDED) if error.code == "PEER_UPGRADE_REQUIRED" else None


__all__ = ["DeviceMoves"]
