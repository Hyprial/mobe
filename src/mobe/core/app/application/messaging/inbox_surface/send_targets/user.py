"""Platform copies of messages to users.

For a local bound UID, the inbox owns the message and its acknowledgement.
The sender Cell supplies targets for a separate platform copy. A direct
operator send can instead use its selected receiving device; an inbound
adapter message does not go back out. The daemon reserves the copy before
posting, including for text without attachments. A same-operation retry
reads its receipt rather than choosing a new chat or uploading again.

The existing cross-owner transport callbacks are separate from this local
sender Cell path. A local attachment never enters a cross-owner request.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, replace
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from mobe.kernel import (
    ADAPTER_URI_PREFIX,
    DaemonRequestError,
    canonical_agent_uri,
    canonical_user_uri,
    ipc_errors,
    is_user_id_segment,
    member_actor_parts,
    parse_agent_uri,
)
from mobe.core.edge.adapters.transport.network.interface import push_selected_copy
from mobe.core.edge.adapters.transport.network.route_delivery import RouteResource
from mobe.core.edge.adapters.transport.network.route_push import (
    CopyTarget,
    PushOutcome,
    fold_outcomes,
    push_user_copy,
)
from mobe.core.domain.cells.structure.lookup import user_push_targets
from mobe.core.domain.cells.structure.parse import (
    ADAPTER_ROLE,
    CellStructure,
    parse_structure,
)
from mobe.core.app.composition.cells import cell_runtime
from mobe.core.domain.cells.kinds.user.interface import delivery_digest
from mobe.core.app.application.messaging.delivery.wake import observe_user_request
from mobe.core.runtime.ports.interface import (
    HandoffError,
    UserDeliveryRequest,
    UserDeliveryResult,
    UserDeliveryTarget,
)
from mobe.core.edge.api.ipc.params import JsonObject


def send_to_user_target(
    app: Any,
    deliveries: list[JsonObject],
    *,
    target: str,
    index: int,
    operation_id: str,
    source: str,
    text: str,
    conversation: str,
) -> None:
    """Deliver one message.send to a ``user:`` target and record its delivery."""

    target_key = f"{operation_id}:{target}"
    message_id = str(
        uuid5(NAMESPACE_URL, f"mobe:send:{target_key}:{index}")
    )
    try:
        user_target = UserDeliveryTarget.parse(target)
    except ValueError as error:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT, str(error)
        ) from error
    if app._user_delivery is None:
        raise DaemonRequestError(
            ipc_errors.USER_DELIVERY_UNAVAILABLE,
            "user delivery transport is unavailable",
            {"target": target, "messageId": message_id},
        )
    user_request = UserDeliveryRequest(
        message_id=message_id,
        idempotency_key=target_key,
        owner=user_target.owner,
        sender=source,
        message=text,
        conversation_id=conversation,
    )
    observe_user_request(app, "send", user_request)
    outcome = app._user_delivery.deliver(user_request)
    if not outcome.accepted:
        raise DaemonRequestError(
            outcome.code or ipc_errors.USER_DELIVERY_FAILED,
            outcome.message or "user delivery failed",
            {"target": target, "messageId": outcome.message_id},
        )
    deliveries.append(
        {
            "target": target,
            "messageId": outcome.message_id,
            "accepted": True,
            "queued": False,
            "receiverAdapter": True,
            **(
                {"nativeMessageId": outcome.native_message_id}
                if outcome.native_message_id is not None
                else {}
            ),
            **({"duplicate": True} if outcome.duplicate else {}),
        }
    )
    app._log(
        "info",
        "daemon",
        "send.received",
        messageId=outcome.message_id,
        correlationId=outcome.message_id,
        node="daemon-send",
        conversationId=conversation,
        sender=source,
        target=target,
        **(
            {"nativeMessageId": outcome.native_message_id}
            if outcome.native_message_id is not None
            else {}
        ),
    )


_BOUND = "bound"
_UNBOUND = "unbound"
_UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class _SenderCell:
    """The cell whose data decides the copy, and which member emits."""

    kind: str
    cell_id: str | None = None
    structure: CellStructure | None = None
    member: str | None = None


def _is_adapter_address(address: object) -> bool:
    return isinstance(address, str) and address.startswith(ADAPTER_URI_PREFIX)


def _sender_cell(app: Any, subject: str) -> _SenderCell:
    """The sender's cell for the owner copy (contract 3.2 rows 1 to 6)."""

    parsed = parse_agent_uri(subject)
    if parsed is None:
        return _SenderCell(_UNBOUND)
    owner, machine, short = parsed
    parts = member_actor_parts(short)
    address = subject if parts is None else canonical_agent_uri(owner, machine, parts[0])
    agent = app.agents.get(address)
    if agent is None or agent.owner != app.owner or agent.machine != app.node_id:
        return _SenderCell(_UNBOUND)
    cell = _lookup_cell(app, agent.cell_id)
    if cell is None:
        return _SenderCell(_UNAVAILABLE)
    if cell.kind != "agent" or cell.retired:
        return _SenderCell(_UNBOUND)
    try:
        structure = parse_structure(cell)
    except Exception:  # noqa: BLE001 - an unparsable cell is an unknown binding
        return _SenderCell(_UNAVAILABLE)
    if not structure.adapter_members:
        return _SenderCell(_UNBOUND)
    member = structure.entry if parts is None else parts[1]
    return _SenderCell(_BOUND, cell.cell_id, structure, member)


def _lookup_cell(app: Any, cell_id: str) -> Any:
    runtime = cell_runtime(app)
    try:
        return None if runtime is None else runtime.lookup(cell_id)
    except Exception:  # noqa: BLE001 - an unreadable cell is an unknown binding
        return None


def agent_cell_names_a_chat(app: Any) -> bool:
    """Whether some agent cell already composed here has an adapter-role member.

    The user agent cell is one of them.  Best-effort for the reply-path
    hint: a runtime that is not composed yet answers False, so the caller
    keeps its own rule.
    """

    runtime = getattr(app, "_cell_runtime", None)
    if runtime is None:
        return False
    try:
        return any(
            parse_structure(cell).adapter_members
            for cell in runtime.index().of_kind("agent")
        )
    except Exception:  # noqa: BLE001 - a hint never fails the send
        return False


_SKIPPED = {
    _UNAVAILABLE: ("cell-unavailable", ipc_errors.USER_DELIVERY_UNAVAILABLE),
    _UNBOUND: ("sender-cell-unbound", ipc_errors.TARGET_UNRESOLVED),
}


def _sender_copy_targets(cell: _SenderCell) -> tuple[tuple[CopyTarget, ...], str | None, str | None]:
    if cell.kind in _SKIPPED:
        skipped, code = _SKIPPED[cell.kind]
        return (), skipped, code
    assert cell.structure is not None and cell.cell_id is not None
    if cell.member is None:
        return (), "sender-member-unknown", ipc_errors.TARGET_UNRESOLVED
    targets = _copy_targets(cell.structure, user_push_targets(cell.structure, cell.member))
    if not targets:
        return (), "sender-cell-silent", ipc_errors.TARGET_UNRESOLVED
    return targets, None, None


def _resource_fields(outcomes: tuple[PushOutcome, ...] | None) -> JsonObject:
    posted = [row for item in outcomes or () for row in item.resource_deliveries]
    return {"resourceDeliveries": posted} if posted else {}


def _copy_targets(structure: CellStructure, targets: tuple[Any, ...]) -> tuple[CopyTarget, ...]:
    return tuple(_copy_target(structure, target.member, target.route) for target in targets)


def _copy_target(structure: CellStructure, name: str, route: str | None) -> CopyTarget:
    member = structure.member(name)
    return CopyTarget(
        member=name, route=route,
        adapter=None if member is None else member.adapter,
        is_adapter_member=member is not None and member.role == ADAPTER_ROLE,
    )


def _bound_owner_target(app: Any, owner: str) -> str | None:
    if not isinstance(owner, str) or not is_user_id_segment(owner) or owner != app._bound_inbox_uid():
        return None
    return canonical_user_uri(owner)


def accepts_owner_copy(app: Any, owner: str) -> bool:
    """Only the selected device accepts new deliveries to this bound UID."""
    target = _bound_owner_target(app, owner)
    return target is not None and app._owner_copy_policy(target) is not None


def original_owner_copy(app: Any, request: UserDeliveryRequest) -> UserDeliveryResult | None:
    """Read a signed receipt in the receiving home's current identity scope."""
    target = _bound_owner_target(app, request.owner)
    if target is None:
        return None
    return app._original_owner_device_copy(replace(request, owner=target))


def push_owner_copy(app: Any, request: UserDeliveryRequest) -> UserDeliveryResult | None:
    """Forward an outer UID request through the selected owner's signed hop."""
    target = _bound_owner_target(app, request.owner)
    if target is None:
        return None
    return app._submit_owner_device_copy(replace(request, owner=target))


def _log_user_push(
    app: Any,
    *,
    message_id: str,
    conversation: str,
    source: str,
    target: str,
    pushed: bool,
    code: str | None,
    skipped: str | None,
    outcomes: tuple[PushOutcome, ...] | None,
    error_type: str | None = None,
) -> None:
    app._log(
        "info" if pushed and code is None else "warn",
        "daemon",
        "send.user_push",
        messageId=message_id,
        conversationId=conversation,
        sender=source,
        target=target,
        pushed=pushed,
        **({} if code is None else {"code": code}),
        **({} if skipped is None else {"pushSkipped": skipped}),
        **({} if outcomes is None else {"targets": [item.log_fields() for item in outcomes]}),
        **({} if error_type is None else {"errorType": error_type}),
    )


def _original_copy_reply(app, attempts, operation, fingerprint, target, destination, stored):
    if stored is not None:
        return stored
    receiver = app._local_owner_receiver
    if receiver is not None and destination and "selection" in destination:
        receipt = receiver.original_local_copy(target, destination["selection"], operation, fingerprint)
        if receipt is not None:
            return attempts.settle(operation, fingerprint, receipt)
    return {"pushed": False, "pushCode": ipc_errors.SUBMIT_OUTCOME_UNKNOWN}


def push_recorded_user_message(
    app: Any,
    *,
    caller: Any,
    target: str,
    operation_id: str,
    message_id: str,
    source: str,
    text: str,
    conversation: str,
    resources: tuple[RouteResource, ...] = (),
    replay: bool = False,
) -> JsonObject:
    """Return the sender Cell's optional platform copy receipt, never an inbox ACK."""
    if caller.via == "adapter" or _is_adapter_address(caller.subject) or _is_adapter_address(source):
        return {}
    owner = UserDeliveryTarget.parse(target).owner
    operation = f"local-copy:{message_id}"
    fingerprint = delivery_digest([
        target, caller.subject, source, conversation, text,
        [[r.kind, r.name, r.media_type, hashlib.sha256(r.data).hexdigest()] for r in resources],
    ])
    code = ipc_errors.USER_DELIVERY_UNAVAILABLE
    try:
        if app._bound_inbox_uid() != owner:
            return {"pushed": False, "pushCode": ipc_errors.TARGET_UNRESOLVED}
        attempts = app._user_push_attempts
        if replay:
            code = ipc_errors.SUBMIT_OUTCOME_UNKNOWN
            return _original_copy_reply(app, attempts, operation, fingerprint, target, *attempts.lookup(operation, fingerprint))
        cell = _sender_cell(app, caller.subject)
        targets, skipped, push_code = _sender_copy_targets(cell)
        cell_id = cell.cell_id
        direct_operator = caller.via == "operator" and caller.on_behalf_of is None
        receiver = app._local_owner_receiver if direct_operator and cell.kind == _UNBOUND else None
        permit = receiver.local_copy_permit(target) if receiver is not None else None
        if permit is not None:
            cell_id = receiver.cell_id
            skipped, push_code = None, None
        destination = {"cell": cell_id, "member": cell.member, "targets": [asdict(t) for t in targets]}
        if permit is not None:
            destination["selection"] = permit.selection.document()
        first, original, stored = attempts.reserve(operation, fingerprint, destination)
        if not first:
            code = ipc_errors.SUBMIT_OUTCOME_UNKNOWN
            return _original_copy_reply(app, attempts, operation, fingerprint, target, original, stored)
        if app._bound_inbox_uid() != owner:
            return attempts.settle(operation, fingerprint, {"pushed": False, "pushCode": ipc_errors.TARGET_UNRESOLVED})
        key = f"{operation_id}:{target}"
        observe_user_request(app, "send", UserDeliveryRequest(message_id, key, owner, source, text, conversation))
        outcomes = ()

        def post(admitted):
            nonlocal outcomes
            if permit is not None:
                outcomes = (push_selected_copy(app, cell_id, permit.selection, text, source, key, resources, admitted, permit.route_snapshot),)
            else:
                outcomes = push_user_copy(app, cell_id=cell_id, targets=targets, text=text,
                                          sender=source, target_key=key, resources=resources, admitted=admitted)
            sent, failure = fold_outcomes(outcomes)
            native = next((mid for o in outcomes for mid in o.native_message_ids), None) if permit else None
            return {"pushed": sent, **({"via": "selected-device" if permit else "cell"} if sent else {}),
                    **({"nativeMessageId": native} if native else {}),
                    **({"pushCode": failure} if failure else {}), **_resource_fields(outcomes)}

        if targets or permit is not None:
            code = ipc_errors.SUBMIT_OUTCOME_UNKNOWN
            if permit is not None:
                result = receiver.submit_local_copy(target, permit, operation, fingerprint, post)
            else:
                result = post(lambda: app._bound_inbox_uid() == owner)
        else:
            result = {"pushed": False, "pushCode": push_code}
        receipt = attempts.settle(operation, fingerprint, result)
        pushed, push_code = receipt["pushed"], receipt.get("pushCode")
    except HandoffError as error:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error), {"messageId": message_id}) from error
    except Exception as error:
        _log_user_push(app, message_id=message_id, conversation=conversation, source=source,
                       target=target, pushed=False, code=code, skipped=None, outcomes=None,
                       error_type=type(error).__name__)
        return {"pushed": False, "pushCode": code}
    _log_user_push(app, message_id=message_id, conversation=conversation, source=source,
                   target=target, pushed=pushed, code=push_code, skipped=skipped, outcomes=outcomes)
    return receipt
