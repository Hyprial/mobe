"""No conversation identity follows from an unauthenticated node name."""

from dataclasses import replace

import pytest
from cryptography.exceptions import InvalidTag

from mobe.core.app.composition.conversations.direct.channel import Device, Channel
from mobe.identity import EncryptionKey


def channel(root, device):
    store = EncryptionKey.Store(state_dir=root, kind="user", subject=device,
                                device_uid=device * 32, fingerprint="f" * 64)
    record = store.ensure()
    return Device("user:" + device, "node-" + device, device * 32, record["keyId"], record["publicKey"]), store


def test_two_active_devices_must_share_the_same_organisation_and_direction(tmp_path):
    a, first = channel(tmp_path / "a", "a")
    b, second = channel(tmp_path / "b", "b")
    c, third = channel(tmp_path / "c", "c")
    alice = Channel("org", "space", "issuer", "user:u.alice", a, b, first)
    bob = Channel("org", "space", "issuer", "user:u.bob", b, a, second)
    outsider = Channel("org", "space", "issuer", "user:u.carol", c, a, third)
    query = alice.seal({"action": "resolve", "body": "unpublished"}, request=True)
    assert b"unpublished" not in query and b"alice" not in query
    assert bob.open(query, request=True)["body"] == "unpublished"
    assert alice.space_id() == bob.space_id()
    for wrong in (outsider, replace(bob, space="other"), replace(bob, issuer="other"),
                  replace(bob, remote=replace(a, owner="user:other"))):
        with pytest.raises((InvalidTag, ValueError)):
            wrong.open(query, request=True)
    with pytest.raises((InvalidTag, ValueError)):
        bob.open(query, request=False)
    with pytest.raises((InvalidTag, ValueError)):
        alice.open(query, request=True)
