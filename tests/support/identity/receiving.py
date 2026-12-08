"""Signed receiving-device selection for an isolated home and its bound User Cell."""

from mobe.core.app.user_key.ipc import signer_for
from mobe.core.domain.cells.kinds.user.interface import DeviceEvent, DeviceRegistry, ReceivingDevice
from mobe.core.domain.cells.model import CellBinding
from mobe.core.domain.cells.ports import CellSpec
from mobe.identity import (
    DeviceRecord, IdentityCredential, identity_credential_path, write_device_record, write_identity_credential,
)


def propose_receiving_device(app, runtime, adapter, route):
    assert runtime.identity.home_bound
    write_identity_credential(
        IdentityCredential(1, app.user_issuer, "fixture-only", "2026-01-01T00:00:00Z", 1),
        identity_credential_path(mobe_home=app.mobe_home),
    )
    device_uid = "11111111111141118111111111111111"
    device = "d." + device_uid
    write_device_record(app.mobe_home, DeviceRecord(app.node_id, app.owner, "nodekey:server", "nodekey:client",
                                                    device_uid=device_uid, name="fixture"))
    store = signer_for(app).store
    store.ensure()
    key = store.load_for_signing()
    event = DeviceEvent.sign(runtime.identity, device, 1, "active", key.key_id, key.public_key, key.private_key)
    registry = DeviceRegistry(runtime.identity, [event])
    cell = runtime.ensure(CellSpec(kind="user", binding=CellBinding.subject("u." + app.user_id),
                                   members=registry.members(), params={"user.issuer": app.user_issuer}))
    assert cell.has_member(device)
    service = app._user_device_delivery(lambda: registry)
    policy = ReceivingDevice(device, 1, adapter, route)
    vote = service.approve_initial(policy, expect_revision=cell.revision)
    return service, registry, policy, {device: vote}, cell.revision
