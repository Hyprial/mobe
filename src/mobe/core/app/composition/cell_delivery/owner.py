"""Bind the internal device-change and UID push operations to the serving daemon."""

from __future__ import annotations

import base64
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mobe.core.app.composition.cells import cell_runtime
from mobe.core.app.user_key.ipc import signer_for
from mobe.core.domain.cells.codec import decode, encode
from mobe.core.domain.cells.kinds.org.interface import signed_roster
from mobe.core.domain.cells.kinds.user.interface import (
    HandoffJournal,
    DeviceEvent,
    DeviceReceiver,
    DeviceRegistry,
    ReceivingDevice,
)
from mobe.core.edge.adapters.storage.user_delivery.interface import SqliteDeliveryRows
from mobe.core.edge.adapters.transport.network.interface import (
    push_selected_route,
    selected_route_available,
    selected_route_snapshot,
)
from mobe.core.runtime.ports.interface import FencedBeforeAdmission, HandoffError
from mobe.identity import UserKey, read_device_record, read_login_generation
from mobe.kernel import ipc_errors, subject_cell_id


_GROUP_ENTRY_PREFIX = b"mobe-group-entry-v1\0"
_GROUP_ENTRY_LOCK_SECONDS = 0.25


def local_signing_identity(app, *, lock_timeout: float = 15.0):
    device = read_device_record(app.mobe_home)
    record = signer_for(app).store.load_for_signing(lock_timeout=lock_timeout)
    if (
        device is None
        or device.owner != app.owner
        or device.device_uid != record.device_uid
        or record.subject != app.user_id
        or not record.private_key
    ):
        raise HandoffError("local signing identity mismatch")
    return "d." + record.device_uid, (
        record.key_id,
        record.public_key,
        record.private_key,
    )


def sign_group_entry(app, header: bytes) -> tuple[str, str]:
    """Sign one group entry header; return this device's public key and the signature.

    The purpose prefix is added here and cannot be chosen, so the signature is
    worthless for any other record. The private key stays inside this call.
    ``UserKey.Busy`` means the key file is locked: try again later. Never call
    this inside an actor turn; it may wait for that lock.
    """
    if not isinstance(header, bytes) or not header:
        raise TypeError("a group entry header must be non-empty bytes")
    _, (_, public, private) = local_signing_identity(app, lock_timeout=_GROUP_ENTRY_LOCK_SECONDS)
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(private, validate=True))
    return public, base64.b64encode(key.sign(_GROUP_ENTRY_PREFIX + header)).decode("ascii")


def roster_signer(app) -> str:
    """The public key that ``sign_roster_rows`` signs for."""
    return local_signing_identity(app, lock_timeout=_GROUP_ENTRY_LOCK_SECONDS)[1][1]


def sign_roster_rows(app, rows: Sequence[bytes]) -> list[bytes]:
    """Sign encoded rows of the organization's device list with this device's key.

    ``sign_statement`` adds the purpose prefix. Besides rows it takes the declaration for
    another managing device; it refuses anything else and bytes that name another signer.
    The waiting and locking rules of ``sign_group_entry`` apply.
    """
    _, (_, _, private) = local_signing_identity(app, lock_timeout=_GROUP_ENTRY_LOCK_SECONDS)
    key = base64.b64decode(private, validate=True)
    return [signed_roster.sign_statement(raw, key) for raw in rows]


def signed_local_device_event(app, identity, nomination):
    """Prove possession for one operator-nominated local device membership event."""
    device, keys = local_signing_identity(app)
    if device != nomination["device"] or keys[0] != nomination["keyId"]:
        raise HandoffError("requested device and key must match the provisioned local device")
    return DeviceEvent.sign(identity, device, nomination["generation"], nomination["state"], *keys)


@dataclass(frozen=True, slots=True)
class LocalCopyPermit:
    selection: ReceivingDevice
    key_id: str
    generation: int
    route_snapshot: tuple


@dataclass(slots=True)
class _ReceiverInstallation:
    receiver: OwnerDeviceDelivery | None = None


def compose_owner_receiver(app, registry_for):
    """Invalidate the previous admission before reading the new serving roster."""
    installation = _ReceiverInstallation()
    app._owner_device_installation = installation
    receiver = OwnerDeviceDelivery(app, registry_for)
    installation.receiver = receiver
    if app._owner_device_installation is not installation:
        raise HandoffError("receiver installation superseded")
    return receiver


class OwnerDeviceDelivery:
    """Internal daemon operations; membership records come from the owner's admitted device registry."""

    def __init__(self, app, registry_for: Callable[[], DeviceRegistry]):
        registry = registry_for()
        runtime = cell_runtime(app)
        device = read_device_record(app.mobe_home)
        if (
            runtime is None
            or runtime.identity != registry.identity
            or not registry.identity.home_bound
        ):
            raise HandoffError("serving User Cell identity is unavailable")
        if device is None or not device.device_uid or device.owner != app.owner:
            raise HandoffError("local device identity is unavailable")
        local_device = "d." + device.device_uid
        self.app = app
        self.runtime = runtime
        self.cell_id = subject_cell_id(
            "user", registry.identity.authority.removeprefix("user:")
        )
        self.device = local_device
        self.registry_for = registry_for
        self.journal = HandoffJournal(
            SqliteDeliveryRows(
                app.state_dir / "user-receiver.sqlite3", HandoffJournal.tables
            ),
            registry.identity.authority,
            registry.identity.issuer,
            local_device,
        )

    def _installed(self):
        return getattr(self.app._owner_device_installation, "receiver", None) is self

    @property
    def receiver(self):
        return self._receiver()

    def _receiver(self, permit=None):
        if not self._installed() or cell_runtime(self.app) is not self.runtime:
            raise HandoffError("serving device generation changed")
        registry = self.registry_for()
        if registry.identity != self.runtime.identity or not self._installed():
            raise HandoffError("serving device generation changed")
        return self.receiver_for_registry(registry, permit)

    def receiver_for_registry(self, registry, permit=None):
        return DeviceReceiver(
            self.device,
            registry,
            self.journal,
            lambda policy: selected_route_available(
                self.app, policy.adapter, policy.route
            ),
            lambda policy, request: push_selected_route(
                self.app, policy.adapter, policy.route, request,
                admitted=(lambda: self.local_copy_permit(request.owner) == permit) if permit else None,
                expected_route=permit.route_snapshot if permit else None,
            ),
        )

    def _cell(self):
        cell = self.runtime.lookup(self.cell_id)
        if cell is None or cell.retired:
            raise HandoffError("owner cell is unavailable")
        return cell

    def _key(self):
        device, keys = local_signing_identity(self.app)
        if device != self.device:
            raise HandoffError("local signing identity mismatch")
        return keys

    def approve_initial(self, policy: ReceivingDevice, *, expect_revision: int) -> dict:
        return self.receiver.approve_initial(
            self._cell(),
            policy,
            expect_revision=expect_revision,
            signing_key=self._key(),
        )

    def select_initial(
        self, policy: ReceivingDevice, approvals: dict, *, expect_revision: int
    ):
        cell = self._cell()
        replay = cell.revision == expect_revision + 1 and ReceivingDevice.from_cell(cell) == policy
        before = (replace(cell, revision=expect_revision,
                          params={k: v for k, v in cell.params.items() if k != "user.delivery"})
                  if replay else cell)
        return self.commit_initial(cell, before, self.receiver, policy, approvals, expect_revision=expect_revision)

    def commit_initial(self, cell, before, receiver, policy, approvals, *, expect_revision, pairing_fingerprint=None):
        receiver.check_initial(before, policy, expect_revision=expect_revision, approvals=approvals,
                               pairing_fingerprint=pairing_fingerprint)
        selected = cell if cell.revision == expect_revision + 1 else self.runtime.update(
            cell.cell_id, members=before.members, params={**cell.params, "user.delivery": policy.document()},
            expect_revision=expect_revision,
        )
        self.journal.install(policy.document(), (), local_key_id=approvals[self.device]["keyId"], pairing_fingerprint=pairing_fingerprint)
        return selected

    def offer(self, successor: ReceivingDevice, *, expect_revision: int) -> dict:
        return self.receiver.offer(
            self._cell(),
            successor,
            expect_revision=expect_revision,
            signing_key=self._key(),
        )

    def release(
        self, successor: ReceivingDevice, ready: dict, *, expect_revision: int
    ) -> dict:
        cell = self._cell()
        evidence = self.receiver.release(
            cell,
            successor,
            ready,
            expect_revision=expect_revision,
            signing_key=self._key(),
        )
        return {
            "before": encode(cell),
            "successor": successor.document(),
            "handoff": evidence,
        }

    def accept(self, transfer: dict):
        before = decode(transfer["before"])
        successor = ReceivingDevice(**transfer["successor"])
        after = replace(
            before,
            params={**before.params, "user.delivery": successor.document()},
            revision=before.revision + 1,
        )
        receiver = self.receiver
        key_id = self._key()[0]
        rows, lineage = receiver.verified_transfer(before, after, transfer["handoff"], local_key_id=key_id)
        current = self._cell()
        if current == before:
            current = self.runtime.update(
                current.cell_id, params=after.params, expect_revision=before.revision
            )
        if (
            current.revision != after.revision
            or current.params != after.params
            or current.members != before.members
        ):
            raise HandoffError("local cell changed during handoff")
        pairing = receiver.registry.pairing
        self.journal.install(successor.document(), rows, local_key_id=key_id,
                             pairing_fingerprint=pairing.fingerprint if pairing else None, lineage=lineage)
        return current

    def local_copy_permit(self, target: str) -> LocalCopyPermit | None:
        """Read the live roster, committed selection and this receiver's installation."""
        generation = read_login_generation(self.app.mobe_home)
        if (generation is None or not self._installed()
                or target != self.runtime.identity.authority or target.removeprefix("user:") != self.app._bound_inbox_uid()):
            return None
        try:
            receiver = self.receiver
            cell = self._cell()
            selection = receiver.local_selection(cell)
        except HandoffError:
            return None
        device = read_device_record(self.app.mobe_home)
        try:
            store = signer_for(self.app).store
        except UserKey.Error:
            return None
        if (device is None or not device.device_uid or device.owner != self.app.owner
                or "d." + device.device_uid != self.device or store.device_uid != device.device_uid
                or store.subject != self.app.user_id or store.owner != self.app.owner):
            return None
        key = store.status()
        if (not key.get("keyId") or key["state"] in {"absent", "quarantined", "retired"}
                or receiver.registry.signing_key(self.device, key["keyId"]) != key["publicKey"]
                or not receiver.holds_local_selection(cell, selection, key["keyId"])):
            return None
        route = selected_route_snapshot(self.app, selection.adapter, selection.route)
        return None if route is None else LocalCopyPermit(selection, key["keyId"], generation, route)

    def original_local_copy(self, target, selection, operation, fingerprint):
        if (selection.get("device") != self.device or not self._installed()
                or self.runtime.identity.authority != target or self.app._bound_inbox_uid() != target.removeprefix("user:")):
            return None
        try:
            return self.journal.receipt(operation, fingerprint)
        except HandoffError:
            return None

    def submit_local_copy(self, target, permit, operation, fingerprint, post):
        """Fence local attachment and text posts with the same journal as device handoff."""
        refused = {"pushed": False, "pushCode": ipc_errors.TARGET_UNRESOLVED}
        unknown = {"pushed": False, "pushCode": ipc_errors.SUBMIT_OUTCOME_UNKNOWN}
        still_admitted = True

        def admitted():
            nonlocal still_admitted
            if still_admitted:
                try:
                    still_admitted = self.local_copy_permit(target) == permit
                except Exception:
                    still_admitted = False
            return still_admitted

        if not admitted():
            return refused
        try:
            first = self.journal.admit(permit.selection.document(), operation, fingerprint, local_key_id=permit.key_id)
        except FencedBeforeAdmission:
            return refused
        if not first:
            return self.journal.receipt(operation, fingerprint) or unknown
        receipt = post(admitted)
        if receipt.get("pushCode") != ipc_errors.SUBMIT_OUTCOME_UNKNOWN:
            self.journal.settle(operation, fingerprint, receipt)
        return receipt

    def deliver(self, request):
        return self.receiver.deliver(self._cell(), request)

    def deliver_confirmed(self, request, destination):
        permit = self.local_copy_permit(request.owner)
        if permit is None or permit.selection.document() != destination:
            raise HandoffError("local receiver is no longer admitted")
        return self._receiver(permit).deliver(self._cell(), request, local_key_id=permit.key_id)

    def receipt(self, request, *, original=None):
        return self.receiver.receipt(request, original=original)

    def listen(self, session, keys, *, local_confirmations=False):
        from .peer import SelectedDeviceEndpoint

        return SelectedDeviceEndpoint(session, keys, self, local_confirmations=local_confirmations)
