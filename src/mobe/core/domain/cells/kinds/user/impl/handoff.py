"""Daemon-side handoff between two registered User Cell receiving devices."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, replace

from mobe.core.domain.cells.model import Cell
from mobe.core.runtime.ports.interface import (
    FencedBeforeAdmission,
    HandoffError,
    ReceivingJournal,
    UserDeliveryRequest,
    UserDeliveryResult,
)
from mobe.kernel import ipc_errors

from ..pairing.transfer import accepted_lineage, release_origin, verify_predecessors
from .devices import DeviceRegistry
from .proofs import digest, sign, verify
from .selection import ReceivingDevice

_PURPOSE = "mobe-user-delivery-handoff-v1"


def operation_identity(request: UserDeliveryRequest) -> tuple[str, str]:
    return request.operation_key, request.fingerprint


class DeviceReceiver:
    def __init__(
        self,
        device: str,
        registry: DeviceRegistry,
        journal: ReceivingJournal,
        available: Callable[[ReceivingDevice], bool],
        push: Callable[[ReceivingDevice, UserDeliveryRequest], UserDeliveryResult],
    ):
        self.device = device
        self.registry = registry
        self.journal = journal
        self.available = available
        self.push = push

    def _owner(self, cell: Cell) -> None:
        identity = self.registry.identity
        if (
            not identity.home_bound
            or cell.kind != "user"
            or cell.retired
            or cell.authority != identity.authority
            or cell.params["user.issuer"] != identity.issuer
        ):
            raise HandoffError("cell does not match bound identity")

    def _eligible(self, cell: Cell, selection: ReceivingDevice) -> None:
        if (
            not cell.has_member(selection.device)
            or self.registry.state(selection.device) != "active"
        ):
            raise HandoffError("receiving device is not an active member")

    def _local(self, cell: Cell, selection: ReceivingDevice) -> None:
        self._owner(cell)
        self._eligible(cell, selection)
        if selection.device != self.device or not self.available(selection):
            raise HandoffError("local device or adapter route unavailable")

    def _initial(
        self, cell: Cell, first: ReceivingDevice, expect_revision: int, pairing_fingerprint: str | None = None
    ) -> dict:
        self._owner(cell)
        self._eligible(cell, first)
        if (
            cell.revision != expect_revision
            or first.epoch != 1
            or ReceivingDevice.from_cell(cell) is not None
        ):
            raise HandoffError(
                "initial selection requires the expected unconfigured cell"
            )
        members = sorted(member.ref for member in cell.members)
        if members != [member.ref for member in self.registry.members()]:
            raise HandoffError(
                "initial selection requires the complete admitted device roster"
            )
        return {
            "purpose": "mobe-user-delivery-bootstrap-v1",
            **({"pairing": pairing_fingerprint} if pairing_fingerprint is not None else {}),
            "authority": cell.authority,
            "issuer": cell.params["user.issuer"],
            "cell": cell.cell_id,
            "revision": cell.revision,
            "members": members,
            "to": first.document(),
        }

    def approve_initial(self, cell, first, *, expect_revision, signing_key, pairing_fingerprint=None, resume=False) -> dict:
        header = self._initial(cell, first, expect_revision, pairing_fingerprint)
        if first.device == self.device:
            self._local(cell, first)
        proof = sign(self.registry, self.device, signing_key, header)
        if pairing_fingerprint is None:
            self.journal.vote(digest(first.document()))
        else:
            self.journal.vote(digest(first.document()), evidence=digest(header), resume=resume)
        return proof

    def check_initial(
        self,
        cell: Cell,
        first: ReceivingDevice,
        *,
        expect_revision: int,
        approvals: dict,
        pairing_fingerprint: str | None = None,
    ) -> None:
        self._local(cell, first)
        header = self._initial(cell, first, expect_revision, pairing_fingerprint)
        if (
            first.device not in approvals
            or not set(approvals).issubset(header["members"])
            or len(approvals) * 2 <= len(header["members"])
        ):
            raise HandoffError("waiting for a majority of the initial device roster")
        for device, proof in approvals.items():
            verify(self.registry, device, proof, header)

    def paired_initial_vote(self, cell, pairing, policy, *, expect_revision, signing_key, selecting):
        """Prepare UC08's vote for this origin, or acknowledge its locally installed result."""
        identity = self.registry.identity
        if (not pairing.confirmation or pairing.authority != identity.authority or pairing.issuer != identity.issuer
                or pairing.initial_device != policy.device or policy.epoch != 1
                or not self.registry.signing_key(pairing.initial_device, pairing.initial_key_id)):
            raise HandoffError("the paired initial device key is unavailable for this receiving selection")
        if self.device == pairing.initial_device and signing_key[0] != pairing.initial_key_id:
            raise HandoffError("the initial device key no longer matches the pairing")
        if selecting and self.device != pairing.initial_device:
            raise HandoffError("only the designated initial device may install the first receiving selection")
        current = ReceivingDevice.from_cell(cell)
        if current is None:
            before = cell if cell.members else replace(cell, members=self.registry.members())
        else:
            if not selecting or current != policy or cell.revision != expect_revision + 1:
                raise HandoffError("an existing receiving selection requires a signed handoff")
            self.local_selection(cell)
            if self.journal.permits_local_copy(policy.document(), signing_key[0]):
                return None
            before = replace(cell, revision=expect_revision,
                             params={k: v for k, v in cell.params.items() if k != "user.delivery"})
        approval = self.approve_initial(before, policy, expect_revision=expect_revision, signing_key=signing_key,
                                        pairing_fingerprint=pairing.fingerprint, resume=current is not None)
        return before, approval

    def holds_local_selection(self, cell, selection, key_id, *, accepting=True):
        pairing = self.registry.pairing
        origin = None
        if pairing is not None:
            if selection.epoch == 1:
                if (selection.device, key_id) != (pairing.initial_device, pairing.initial_key_id):
                    return False
            else:
                origin = pairing.fingerprint
                try:
                    lineage = self.journal.receiving_lineage(selection.document(), key_id, origin)
                    revision = verify_predecessors(self.registry, cell.cell_id, lineage, selection, key_id)
                    if cell.revision <= revision:
                        return False
                except (HandoffError, TypeError, ValueError):
                    return False
        return self.journal.holds_local_copy(selection.document(), key_id, accepting=accepting, pairing_fingerprint=origin)

    def _operation(self, request: UserDeliveryRequest) -> tuple[str, str]:
        if request.owner != self.registry.identity.authority or not all(
            isinstance(value, str) and value
            for value in (
                request.message_id,
                request.idempotency_key,
                request.sender,
                request.conversation_id,
                request.message,
            )
        ):
            raise HandoffError("request does not identify an operation for this owner")
        return operation_identity(request)

    def _result(self, request, result):
        if result is not None and result.message_id != request.message_id:
            raise HandoffError("receipt message does not match operation")
        if result is None:
            return UserDeliveryResult(
                request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN
            )
        if result.accepted or result.definitely_not_sent:
            operation, fingerprint = self._operation(request)
            self.journal.settle(operation, fingerprint, asdict(result))
        return result

    @staticmethod
    def _not_admitted(request):
        return UserDeliveryResult(
            request.message_id,
            False,
            code=ipc_errors.USER_DELIVERY_UNAVAILABLE,
            definitely_not_sent=True,
        )

    def receipt(
        self, request: UserDeliveryRequest, *, original=None
    ) -> UserDeliveryResult:
        operation, fingerprint = self._operation(request)
        try:
            stored = self.journal.receipt(operation, fingerprint, original=original)
        except FencedBeforeAdmission:
            return self._not_admitted(request)
        if stored is None:
            return UserDeliveryResult(
                request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN
            )
        return replace(UserDeliveryResult(**stored), duplicate=True)

    def reconcile(
        self, request: UserDeliveryRequest, query: Callable
    ) -> UserDeliveryResult:
        previous = self.receipt(request)
        if previous.accepted or previous.definitely_not_sent:
            return previous
        return self._result(request, query(request))

    def local_selection(self, cell: Cell) -> ReceivingDevice:
        policy = ReceivingDevice.from_cell(cell)
        if policy is None:
            raise HandoffError("no selected receiver")
        self._local(cell, policy)
        return policy

    def deliver(self, cell: Cell, request: UserDeliveryRequest, *, local_key_id=None) -> UserDeliveryResult:
        policy = self.local_selection(cell)
        operation, fingerprint = self._operation(request)
        try:
            admitted = self.journal.admit(policy.document(), operation, fingerprint, local_key_id=local_key_id)
        except FencedBeforeAdmission:
            return self._not_admitted(request)
        if not admitted:
            return self.receipt(request)
        try:
            result = self.push(policy, request)
        except (TimeoutError, ConnectionError):
            result = None
        return self._result(request, result)

    def _offer_header(self, cell, successor):
        return {
            "purpose": "mobe-user-delivery-ready-v1",
            "authority": cell.authority,
            "issuer": cell.params["user.issuer"],
            "cell": cell.cell_id,
            "revision": cell.revision,
            "to": successor.document(),
        }

    def offer(self, cell, successor, *, expect_revision, signing_key) -> dict:
        self._local(cell, successor)
        old = ReceivingDevice.from_cell(cell)
        if (
            old is None
            or cell.revision != expect_revision
            or successor.epoch != old.epoch + 1
        ):
            raise HandoffError("stale device selection")
        return sign(
            self.registry, self.device, signing_key, self._offer_header(cell, successor)
        )

    def release(
        self,
        cell: Cell,
        successor: ReceivingDevice,
        ready: dict,
        *,
        expect_revision: int,
        signing_key: tuple,
    ) -> dict:
        self._owner(cell)
        old = ReceivingDevice.from_cell(cell)
        if (
            old is None
            or old.device != self.device
            or cell.revision != expect_revision
            or successor.epoch != old.epoch + 1
        ):
            raise HandoffError("stale device selection")
        self._eligible(cell, successor)
        verify(
            self.registry, successor.device, ready, self._offer_header(cell, successor)
        )
        pairing = self.registry.pairing
        if pairing is not None and (
            self.registry.signing_key(old.device, signing_key[0]) != signing_key[1]
            or not self.holds_local_selection(cell, old, signing_key[0], accepting=False)
        ):
            raise HandoffError("the original receiver has no installation for this pairing")
        if pairing is None:
            rows = self.journal.release(old.document(), successor.document())
        else:
            rows = self.journal.release(old.document(), successor.document(), pairing_fingerprint=pairing.fingerprint,
                                        successor_key_id=ready["keyId"])
        header = self._header(cell, old, successor, rows)
        evidence = {"receipts": rows, "proof": sign(self.registry, self.device, signing_key, header)}
        if pairing is not None:
            previous = [] if old.epoch == 1 else self.journal.receiving_lineage(old.document(), signing_key[0], pairing.fingerprint)
            evidence["origin"] = release_origin(self.registry, signing_key, header, ready["keyId"], previous)
        return evidence

    def _header(self, cell, old, successor, rows) -> dict:
        return {
            "purpose": _PURPOSE,
            "authority": cell.authority,
            "issuer": cell.params["user.issuer"],
            "cell": cell.cell_id,
            "revision": cell.revision,
            "from": old.document(),
            "to": successor.document(),
            "receiptsDigest": digest(rows),
        }

    def check_handoff(self, before: Cell, after: Cell, handoff: dict, *, local_key_id=None) -> list:
        rows, _ = self.verified_transfer(before, after, handoff, local_key_id=local_key_id)
        return rows

    def verified_transfer(self, before: Cell, after: Cell, handoff: dict, *, local_key_id=None):
        self._owner(before)
        old = ReceivingDevice.from_cell(before)
        new = ReceivingDevice.from_cell(after)
        if (
            old is None
            or new is None
            or new.epoch != old.epoch + 1
            or after.revision != before.revision + 1
        ):
            raise HandoffError("handoff does not match successive revisions")
        self._local(after, new)
        if (
            before.authority != after.authority
            or before.cell_id != after.cell_id
            or before.members != after.members
        ):
            raise HandoffError("handoff changed the cell subject or roster")
        rows = handoff.get("receipts")
        if not isinstance(rows, list):
            raise HandoffError("missing handoff receipts")
        header = self._header(before, old, new, rows)
        verify(self.registry, old.device, handoff.get("proof"), header)
        pairing = self.registry.pairing
        lineage = (accepted_lineage(self.registry, self.journal, header, handoff, old, new, local_key_id)
                   if pairing is not None else None)
        return rows, lineage

    def activate(self, before: Cell, after: Cell, handoff: dict, *, local_key_id=None) -> None:
        rows, lineage = self.verified_transfer(before, after, handoff, local_key_id=local_key_id)
        selection = ReceivingDevice.from_cell(after)
        pairing = self.registry.pairing
        if pairing is None:
            self.journal.install(selection.document(), rows)
        else:
            self.journal.install(selection.document(), rows, local_key_id=local_key_id,
                                 pairing_fingerprint=pairing.fingerprint, lineage=lineage)
