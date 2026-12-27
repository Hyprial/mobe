"""Confirm both devices with a fresh authority view and hand one key to the peer."""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import json
import secrets
from threading import Lock
from typing import Any, Protocol

from .channel import KEY_BYTES, EncryptedMoveChannel, Failure, Limits, redacted_failure

_OFFER_FIELDS = {"v", "spaceId", "deviceId", "revision", "ciphertext"}
_MAX_OFFER_BYTES = 16_384
_MAX_ID_BYTES = 512
_MAX_ACTIVE_TARGET_CHANNELS = 64
_KEY_SECONDS = 10.0


class _Roster(Protocol):
    @property
    def uid(self) -> str | None: ...

    @property
    def device_id(self) -> str: ...

    @property
    def in_organisation(self) -> bool: ...

    @property
    def complete(self) -> bool: ...

    @property
    def views(self) -> tuple[Mapping[str, Any], ...]: ...

    @property
    def removed(self) -> frozenset[str]: ...


class _KeyPort(Protocol):
    def seal_move_key(self, params: Mapping[str, Any], *, deadline: float | None = None) -> dict[str, Any]: ...

    def open_move_key(self, params: Mapping[str, Any], *, deadline: float | None = None) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class _Device:
    device_id: str
    uid: str
    master_public: str
    server_public: str
    space_id: str
    tailnet_id: str
    revision: str
    tailnet_revision: int
    local_device_id: str
    local_master_public: str
    local_server_public: str


def _text(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > _MAX_ID_BYTES or len(value.encode()) > _MAX_ID_BYTES:
        raise ValueError
    return value


def _own_device(view: Mapping[str, Any], state: _Roster, device_id: str) -> _Device | None:
    local_id = _text(state.device_id)
    members = view["members"]
    if not isinstance(members, (list, tuple)):
        raise ValueError
    local, remote = None, None
    for row in members:
        member_id = row["deviceId"]
        if member_id == local_id:
            if local is not None:
                raise ValueError
            local = row
        elif member_id == device_id:
            if remote is not None:
                raise ValueError
            remote = row
    if local is None or remote is None or local["uid"] != state.uid or remote["uid"] != state.uid:
        return None
    tailnet_revision = view["tailnetRevision"]
    if type(tailnet_revision) is not int or tailnet_revision < 0:
        raise ValueError
    return _Device(
        device_id=device_id,
        uid=_text(state.uid),
        master_public=_text(remote["masterPublic"]),
        server_public=_text(remote["serverPublic"]),
        space_id=_text(view["spaceId"]),
        tailnet_id=_text(view["tailnetId"]),
        revision=_text(view["revision"]),
        tailnet_revision=tailnet_revision,
        local_device_id=local_id,
        local_master_public=_text(local["masterPublic"]),
        local_server_public=_text(local["serverPublic"]),
    )


def _confirmed_device(state: _Roster, device_id: str, space_id: str | None) -> _Device | str:
    if not state.uid:
        return "not-signed-in"
    if device_id == state.device_id:
        return "this-device"
    if not state.in_organisation:
        return "no-organisation"
    incomplete = not state.complete
    for view in state.views:
        try:
            if space_id is not None and _text(view["spaceId"]) != space_id:
                continue
            device = _own_device(view, state, device_id)
        except (KeyError, TypeError, ValueError):
            incomplete = True
            continue
        if device is not None:
            return device
    if incomplete:
        return "authority-unreachable"
    return "device-removed" if device_id in state.removed else "not-your-device"


def _params(device: _Device) -> dict[str, Any]:
    return {
        "tailnetId": device.tailnet_id,
        "spaceId": device.space_id,
        "revision": device.revision,
        "tailnetRevision": device.tailnet_revision,
        "peerDeviceId": device.device_id,
        "peerMasterPublic": device.master_public,
        "peerServerPublic": device.server_public,
        "selfMasterPublic": device.local_master_public,
        "selfServerPublic": device.local_server_public,
    }


def _binding(operation_id: str, uid: str, source: str, target: str, key: bytes) -> dict[str, str]:
    return {
        "senderUid": uid,
        "recipientUid": uid,
        "senderDeviceId": source,
        "recipientDeviceId": target,
        "messageId": operation_id,
        "conversationId": operation_id,
        "digest": hashlib.sha256(key).hexdigest(),
    }


def _unique_fields(items: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(items)
    if len(fields) != len(items):
        raise ValueError
    return fields


def _read_offer(offer: bytes) -> tuple[str, str, str, str] | None:
    if not isinstance(offer, bytes) or not 1 <= len(offer) <= _MAX_OFFER_BYTES:
        return None
    try:
        fields = json.loads(offer, object_pairs_hook=_unique_fields)
        if not isinstance(fields, dict) or fields.keys() != _OFFER_FIELDS:
            return None
        if type(fields["v"]) is not int or fields["v"] != 1:
            return None
        ciphertext = fields["ciphertext"]
        if not isinstance(ciphertext, str) or not ciphertext:
            return None
        return _text(fields["deviceId"]), _text(fields["spaceId"]), _text(fields["revision"]), ciphertext
    except (ValueError, RecursionError):
        return None


def _encoded_key(key: bytes) -> str:
    return base64.urlsafe_b64encode(key).rstrip(b"=").decode("ascii")


def _envelope_refusal(error: BaseException, default: str | None) -> str | None:
    return "upgrade-needed" if getattr(error, "code", None) == "PEER_UPGRADE_REQUIRED" else default


class DeviceMoves:
    def __init__(
        self, rosters: Callable[[str | None], _Roster], keys: _KeyPort, *, failure: Failure, limits: Limits,
    ) -> None:
        self._rosters = rosters
        self._keys = keys
        self._failure = failure
        self._limits = limits
        self._lock = Lock()
        self._active: set[str] = set()

    def _validate_operation(self, operation_id: str) -> None:
        try:
            _text(operation_id)
        except ValueError:
            pass
        else:
            return
        raise self._failure(None)

    def check(self, device_id: str) -> _Device:
        return self._confirm(device_id, None)

    def _confirm(self, device_id: str, space_id: str | None) -> _Device:
        try:
            device_id = _text(device_id)
        except ValueError:
            pass
        else:
            try:
                result = _confirmed_device(self._rosters(space_id), device_id, space_id)
            except BaseException as error:
                failure = redacted_failure(error, self._failure, "authority-unreachable")
            else:
                if isinstance(result, _Device):
                    return result
                failure = self._failure(result)
            raise failure
        raise self._failure("not-your-device")

    def offer(self, operation_id: str, device_id: str) -> tuple[bytes, EncryptedMoveChannel[_Device]]:
        self._validate_operation(operation_id)
        target = self.check(device_id)
        result = self._seal_new_key(operation_id, target)
        if isinstance(result, BaseException):
            raise result
        return result

    def _seal_new_key(
        self, operation_id: str, target: _Device,
    ) -> tuple[bytes, EncryptedMoveChannel[_Device]] | BaseException:
        try:
            key = secrets.token_bytes(KEY_BYTES)
            request = _params(target) | {
                "binding": _binding(operation_id, target.uid, target.local_device_id, target.device_id, key),
                "payload": _encoded_key(key),
            }
            try:
                ciphertext = self._keys.seal_move_key(request, deadline=_KEY_SECONDS)["ciphertext"]
                if not isinstance(ciphertext, str) or not ciphertext or len(ciphertext) > _MAX_OFFER_BYTES:
                    return self._failure("authority-unreachable")
            except BaseException as error:
                return redacted_failure(error, self._failure, _envelope_refusal(error, "authority-unreachable"))
            offer = json.dumps({
                "v": 1, "spaceId": target.space_id, "deviceId": target.local_device_id,
                "revision": target.revision, "ciphertext": ciphertext,
            }, separators=(",", ":")).encode()
            if len(offer) > _MAX_OFFER_BYTES:
                return self._failure("authority-unreachable")
            channel = EncryptedMoveChannel(key, operation_id, target, source=True, failure=self._failure, limits=self._limits)
            return offer, channel
        except BaseException as error:
            return redacted_failure(error, self._failure)

    def accept(self, operation_id: str, offer: bytes) -> EncryptedMoveChannel[_Device]:
        self._validate_operation(operation_id)
        fields = _read_offer(offer)
        if fields is None:
            raise self._failure(None)
        device_id, space_id, revision, ciphertext = fields
        source = self._confirm(device_id, space_id)
        if revision != source.revision:
            raise self._failure(None)
        with self._lock:
            if operation_id in self._active or len(self._active) >= _MAX_ACTIVE_TARGET_CHANNELS:
                raise self._failure(None)
            self._active.add(operation_id)
        try:
            result = self._open_key(operation_id, source, ciphertext)
            if not isinstance(result, BaseException):
                return result
        except BaseException:
            self._release(operation_id)
            raise
        self._release(operation_id)
        raise result

    def _release(self, operation_id: str) -> None:
        with self._lock:
            self._active.discard(operation_id)

    def _open_key(
        self, operation_id: str, source: _Device, ciphertext: str,
    ) -> EncryptedMoveChannel[_Device] | BaseException:
        try:
            response = self._keys.open_move_key(_params(source) | {"ciphertext": ciphertext}, deadline=_KEY_SECONDS)
            payload = response["payload"]
            if not isinstance(payload, str) or len(payload) != 43:
                return self._failure(None)
            key = base64.b64decode(payload + "=", altchars=b"-_", validate=True)
            expected = _binding(operation_id, source.uid, source.device_id, source.local_device_id, key)
            if len(key) != KEY_BYTES or _encoded_key(key) != payload or response["binding"] != expected:
                return self._failure(None)
            return EncryptedMoveChannel(
                key, operation_id, source, source=False, failure=self._failure, limits=self._limits,
                on_close=lambda: self._release(operation_id),
            )
        except BaseException as error:
            return redacted_failure(error, self._failure, _envelope_refusal(error, None))
