# Decision record (Personal Tailnet P0 item 4, 2026-12-13):
# - Pins the end-to-end wire model and key-separation findings comparing
#   OrgDirectory member-device rows (DirectoryDevice), org.network projection
#   schemas, OrgNetworkService publication, and the Ed25519 user-device
#   signing-key producer (UserKey.Store + DeviceEvent).
# - Confirms without adding any new field in P0 that persisted organization
#   directory rows carry only Tailcat Curve25519 nodekey: identities and an
#   optional X25519 sealing key pair, never Ed25519 verification keys.
"""Personal Tailnet P0: OrgDirectory vs Ed25519 user-key separation contract tests."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from mobe.core.app.user_key.publication.directory import publish as publish_user_key_dir
from mobe.core.domain.cells.kinds.org.org_directory import models as org_dir_models
from mobe.core.domain.cells.kinds.user.impl.devices import DeviceEvent
from mobe.core.domain.cells.ports import CellIdentity
from mobe.core.edge.api.request_catalog.org import network_specs
from mobe.kernel import ipc_errors, MachineIdentity
from mobe.identity import (
    DeviceRecord,
    DirectoryDevice,
    EncryptionKey,
    UserKey,
    protected_directory_author_allowed,
)


def test_org_directory_wire_model_has_no_ed25519_verification_field() -> None:
    """DirectoryDevice and org.network _DEVICE_VIEW stay closed with zero Ed25519 key fields."""

    allowed_wire_keys = (
        org_dir_models._RECORD_KEYS
        | org_dir_models._OPTIONAL_RECORD_KEYS
        | set(org_dir_models._ENCRYPTION_RECORD_KEYS)
    )
    assert allowed_wire_keys == {
        "deviceId",
        "owner",
        "serverPublic",
        "clientPublic",
        "clientPublicByServer",
        "address",
        "keyGeneration",
        "updatedAt",
        "machineFingerprint",
        "firstPublishedAt",
        "deviceUid",
        "encryptionKeyId",
        "encryptionPublicKey",
    }
    assert not any("ed25519" in key.lower() or "signing" in key.lower() for key in allowed_wire_keys)

    device_view_schema = network_specs._DEVICE_VIEW
    assert device_view_schema["additionalProperties"] is False
    schema_keys = set(device_view_schema["properties"])
    assert "userPublicKey" not in schema_keys
    assert "userKeyId" not in schema_keys
    assert "signingPublicKey" not in schema_keys
    assert "endorsement" not in schema_keys
    assert "deviceEvent" not in schema_keys


def test_user_device_ed25519_key_is_distinct_from_x25519_and_tailcat_node_keys(
    tmp_path: Path,
) -> None:
    """UserKey (Ed25519), EncryptionKey (X25519), and Tailcat DeviceRecord (nodekey:) are separate."""

    device_uid = uuid4().hex
    fingerprint = "c" * 64
    owner = "alice"
    subject = "u.p0-trace-alice"

    signing_store = UserKey.Store(
        state_dir=tmp_path / "state",
        owner=owner,
        subject=subject,
        device_uid=device_uid,
        identity=MachineIdentity("known", "test", fingerprint),
    )
    signing_pub = signing_store.ensure()
    signing_rec = signing_store.load_for_signing()
    assert signing_pub["keyId"].startswith("ed25519:")
    assert signing_rec.private_key is not None

    encryption_store = EncryptionKey.Store(
        state_dir=tmp_path / "state",
        kind="user",
        subject=subject,
        device_uid=device_uid,
        identity=MachineIdentity("known", "test", fingerprint),
    )
    encryption_pub = encryption_store.ensure()
    assert encryption_pub["keyId"].startswith("x25519:")
    assert encryption_pub["publicKey"] != signing_pub["publicKey"]

    identity = CellIdentity(
        authority=f"user:{subject}",
        writer=f"user:{owner}",
        issuer="https://issuer.p0.test",
        home_bound=True,
    )
    event = DeviceEvent.sign(
        identity,
        f"d.{device_uid}",
        1,
        "active",
        signing_rec.key_id,
        signing_rec.public_key,
        signing_rec.private_key,
    )
    assert DeviceEvent.read(identity, event.wire()) == event

    tailcat_record = DeviceRecord(
        device_id=f"d.{device_uid}",
        owner=owner,
        server_public="nodekey:" + "1" * 64,
        client_public="nodekey:" + "2" * 64,
        key_generation=1,
        device_uid=device_uid,
        name="p0-trace-device",
    )
    assert set(tailcat_record.as_record()) == {
        "deviceId",
        "owner",
        "serverPublic",
        "clientPublic",
        "keyGeneration",
    }

    row = DirectoryDevice(
        device_id=tailcat_record.device_id,
        owner=owner,
        server_public=tailcat_record.server_public,
        client_public=tailcat_record.client_public,
        address="tc-trace-addr",
        key_generation=1,
        updated_at=datetime.now(UTC).isoformat(),
        device_uid=device_uid,
        encryption_key_id=encryption_pub["keyId"],
        encryption_public_key=encryption_pub["publicKey"],
    )
    assert row.as_record()["encryptionKeyId"] == encryption_pub["keyId"]

    with pytest.raises(ValueError, match="x25519:"):
        DirectoryDevice(
            device_id=tailcat_record.device_id,
            owner=owner,
            server_public=tailcat_record.server_public,
            client_public=tailcat_record.client_public,
            address="tc-trace-addr",
            key_generation=1,
            updated_at=datetime.now(UTC).isoformat(),
            device_uid=device_uid,
            encryption_key_id=signing_pub["keyId"],
            encryption_public_key=signing_pub["publicKey"],
        )

    with pytest.raises(ValueError, match="unknown keys"):
        DirectoryDevice.from_record(
            {
                **row.as_record(),
                "userKeyId": signing_pub["keyId"],
                "userPublicKey": signing_pub["publicKey"],
            }
        )


def test_legacy_user_keys_directory_section_and_publisher_remain_closed() -> None:
    """OrgDirectory user-keys section is denied for all authors and directory publisher fails closed."""

    assert protected_directory_author_allowed(
        section="user-keys",
        path_principal="user:alice",
        author="user:alice",
        space_owner="user:alice",
    ) is False

    with pytest.raises(UserKey.Error) as caught:
        publish_user_key_dir()
    assert caught.value.code == ipc_errors.USER_KEY_UNBOUND
