"""Private pair queries between two current organisation devices."""

from __future__ import annotations

from dataclasses import astuple, dataclass, field
import json
import os
from pathlib import Path
from typing import Any
from uuid import UUID

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from mobe.core.domain.cells.kinds.org.network.request.operations import member_devices_for_chat
from mobe.identity import EncryptionKey, directory_owner_principal, machine_fingerprint, read_onboarding_subject
from mobe.kernel import canonical_user_uri, is_device_id_segment


def encode(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, sort_keys=True).encode()


@dataclass(frozen=True, slots=True, order=True)
class Device:
    owner: str
    node: str
    uid: str
    key: str
    public: str


@dataclass(frozen=True, slots=True)
class Channel:
    org: str
    space: str
    issuer: str
    source: str
    local: Device
    remote: Device
    store: Any = field(repr=False, compare=False)

    def _derive(self, purpose: str, devices: tuple[Device, Device]) -> bytes:
        context = encode(["mobe/direct-user/v1", purpose, self.space, self.issuer,
                          [astuple(device) for device in devices]])
        shared = self.store.exchange(self.remote.public, key_id=self.local.key)
        return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=context).derive(shared)

    def space_id(self) -> str:
        devices = tuple(sorted((self.local, self.remote)))
        return str(UUID(bytes=self._derive("chat-space", devices)[:16], version=4))

    def seal(self, body: dict, *, request: bool) -> bytes:
        key = self._derive("request" if request else "response", (self.local, self.remote))
        nonce = os.urandom(12)
        return nonce + AESGCM(key).encrypt(nonce, encode(body), None)

    def open(self, data: bytes, *, request: bool) -> dict:
        key = self._derive("request" if request else "response", (self.remote, self.local))
        result = json.loads(AESGCM(key).decrypt(data[:12], data[12:], None))
        if not isinstance(result, dict):
            raise ValueError("bad direct conversation frame")
        return result


def channels(app: Any, *, org: str | None = None, owner: str | None = None,
             node: str | None = None) -> tuple[Channel, ...]:
    bound = app._bound_inbox_uid()
    if not bound or not app._local_delivery or not getattr(app, "_conversation_recorder", None):
        return ()
    subject = read_onboarding_subject(Path(app.mobe_home))
    if not subject or "u." + subject.user_id != bound or not subject.device_uid:
        return ()
    me = directory_owner_principal(app.owner)
    if owner == me or node == app.node_id:
        return ()
    store = EncryptionKey.Store(
        state_dir=Path(app.state_dir), kind="user", subject=subject.user_id,
        device_uid=subject.device_uid, fingerprint=machine_fingerprint(),
    )
    pairs = []
    for name, space_id, records in member_devices_for_chat(app, org=org, owner=owner):
        devices = [
            Device(directory_owner_principal(d.owner), d.device_id, d.device_uid,
                   d.encryption_key_id, d.encryption_public_key)
            for d in records
            if is_device_id_segment(d.device_id) and d.device_uid and d.encryption_key_id and d.encryption_public_key
        ]
        local = [d for d in devices if d.node == app.node_id]
        if len(local) != 1 or local[0].owner != me or local[0].uid != subject.device_uid:
            continue
        for remote in devices:
            if (remote.owner == me or remote.node == app.node_id
                    or remote.key == local[0].key or remote.uid == local[0].uid
                    or (node and remote.node != node) or (owner and remote.owner != owner)):
                continue
            pairs.append(Channel(name, space_id, subject.issuer, canonical_user_uri(bound), local[0], remote, store))
    return tuple(pairs)
