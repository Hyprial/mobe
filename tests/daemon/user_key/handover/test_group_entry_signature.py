"""A group entry signature covers its own prefix and nothing another reader accepts."""

from __future__ import annotations

import base64
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
import pytest

from mobe.core.app.composition.cell_delivery.owner import local_signing_identity, sign_group_entry
from mobe.core.domain.cells.kinds.user.impl import devices
from mobe.identity import UserKey

HEADER = b'{"group":"g1","seq":1}'


def _valid(public, signature, data):
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public)).verify(base64.b64decode(signature), data)
    except InvalidSignature:
        return False
    return True


def test_only_the_prefixed_header_verifies(daemon, monkeypatch):
    daemon.store.ensure()
    public, signature = sign_group_entry(daemon.app, HEADER)
    assert public == daemon.record()["public_key"]
    assert _valid(public, signature, b"mobe-group-entry-v1\0" + HEADER)
    assert not _valid(public, signature, HEADER)

    signed = []
    signing_input = devices._signing_input
    monkeypatch.setattr(devices, "_signing_input", lambda values: signed.append(signing_input(values)) or signed[-1])
    from mobe.core.domain.cells.kinds.user.interface import DeviceEvent
    from mobe.core.domain.cells.ports import CellIdentity

    device, keys = local_signing_identity(daemon.app)
    identity = CellIdentity("u.test-sub", "https://issuer.example.test", daemon.app.owner, True)
    event = DeviceEvent.sign(identity, device, 1, "active", *keys)
    recovery = b"mobe-device-recovery-v1\0" + b"a" * 64
    assert _valid(public, event.signature, signed[0])
    for foreign in (signed[0], recovery):
        assert not _valid(public, sign_group_entry(daemon.app, foreign)[1], foreign)
        assert not _valid(public, event.signature, b"mobe-group-entry-v1\0" + foreign)


@pytest.mark.parametrize("header", [b"", "text", None])
def test_only_header_bytes_are_signed(daemon, header):
    daemon.store.ensure()
    with pytest.raises((TypeError, ValueError)):
        sign_group_entry(daemon.app, header)


def test_a_held_lock_answers_try_again_within_a_quarter_second(daemon):
    daemon.store.ensure()
    sign_group_entry(daemon.app, HEADER)
    daemon.lock.acquire(0.0)
    started = time.perf_counter()
    with pytest.raises(UserKey.Busy):
        sign_group_entry(daemon.app, HEADER)
    assert 0.2 < time.perf_counter() - started < 1.0
    daemon.lock.release()
    assert sign_group_entry(daemon.app, HEADER)
