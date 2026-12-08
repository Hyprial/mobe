"""Platform copies of messages to users.

For a local bound UID, the inbox owns the message and its acknowledgement.
The sender Cell supplies targets for a separate platform copy. A direct
operator send can instead use its selected receiving device; an inbound
adapter message does not go back out. The daemon reserves the copy before
posting, including for text without attachments. A same-operation retry
reads its receipt rather than choosing a new chat or uploading again.

The existing cross-owner transport callbacks are separate from this local
sender Cell path. A local attachment never enters a cross-owner request.

Unpaired installations still support a display-name address. Their adapter
targets come from the sender's Cell or the existing user agent Cell. The
first sent target or an uncertain result is recorded; a definite refusal
can be attempted again. Pairing disables the old incoming display name.
The recorded UID path uses a separate operation and signed original receipt.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from mobe.kernel import (
    ADAPTER_URI_PREFIX,
    DaemonRequestError,
    canonical_agent_uri,
    canonical_user_uri,
    is_user_id_segment,
    ipc_errors,
    is_own_user_uri,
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
from mobe.core.domain.cells.structure.lookup import cell_push_targets, user_push_targets
from mobe.core.domain.cells.structure.parse import (
    ADAPTER_ROLE,
    CellStructure,
    parse_structure,
)
from mobe.core.app.application.messaging.inbox_surface.send_targets import incoming
from mobe.core.app.application.messaging.inbox_surface.send_targets.incoming import (
    original_owner_copy as original_owner_copy,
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
from mobe.core.domain.cells.user_agent.ensure import local_user_agent
from mobe.core.domain.cells.user_agent.local_target import note_user_pushed

_NO_COPY_MESSAGE = "no copy of this message was pushed to the owner's chats"


def send_to_user_target(
    app: Any,
    deliveries: list[JsonObject],
    *,
    caller: Any,
    target: str,
    index: int,
    operation_id: str,
    source: str,
    text: str,
    reply_to: str | None,
    conversation: str,
    resources: tuple[RouteResource, ...] = (),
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
    if is_own_user_uri(target, getattr(app, "owner", None)):
        _hand_off_unqueued(
            app, deliveries, caller=caller, target=target, owner=user_target.owner,
            target_key=target_key, message_id=message_id, source=source, text=text,
            reply_to=reply_to, conversation=conversation, resources=resources,
        )
        return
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


def _hand_off_unqueued(
    app: Any,
    deliveries: list[JsonObject],
    *,
    caller: Any,
    target: str,
    owner: str,
    target_key: str,
    message_id: str,
    source: str,
    text: str,
    reply_to: str | None,
    conversation: str,
    resources: tuple[RouteResource, ...] = (),
) -> None:
    """This owner's push-only send: the push is the only copy."""

    del reply_to
    copy_source = _copy_source(app, caller.subject, source)
    outcomes, skipped, pushed, code = _cell_copy(
        app, copy_source, owner=owner, target_key=target_key,
        message_id=message_id, source=source, text=text, conversation=conversation,
        resources=resources,
    )
    _log_user_push(
        app, message_id=message_id, conversation=conversation, source=source,
        target=target, pushed=pushed, code=code, skipped=skipped, outcomes=outcomes,
    )
    if not pushed:
        unknown = code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
        raise DaemonRequestError(
            str(code),
            "the owner push may have arrived; retry with the same key" if unknown
            else _NO_COPY_MESSAGE,
            {"target": target, "messageId": message_id},
        )
    deliveries.append({
        "target": target, "messageId": message_id, "accepted": True,
        "queued": False, "via": _VIA[copy_source.kind], **({"pushCode": code} if code else {}),
        **_resource_fields(outcomes),
    })
    app._log(
        "info", "daemon", "send.received", messageId=message_id, correlationId=message_id,
        node="daemon-send", conversationId=conversation, sender=source, target=target,
    )


_BOUND = "bound"
_UNBOUND = "unbound"
_UNAVAILABLE = "unavailable"
_USER_AGENT = "user-agent"
_NO_USER_AGENT = "no-user-agent"
_ADAPTER_SENDER = "adapter-sender"
_VIA = {_BOUND: "cell", _USER_AGENT: "user-agent"}


@dataclass(frozen=True, slots=True)
class _SenderCell:
    """The cell whose data decides the copy, and which member emits."""

    kind: str
    cell_id: str | None = None
    structure: CellStructure | None = None
    member: str | None = None


def _is_adapter_address(address: object) -> bool:
    return isinstance(address, str) and address.startswith(ADAPTER_URI_PREFIX)


def _copy_source(app: Any, subject: str, source: str) -> _SenderCell:
    """The sender's own cell when it is bound or unreadable, else the user agent cell."""

    if _is_adapter_address(subject) or _is_adapter_address(source):
        return _SenderCell(_ADAPTER_SENDER)
    sender_cell = _sender_cell(app, subject)
    if sender_cell.kind != _UNBOUND:
        return sender_cell
    return _user_agent_cell(app)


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


def _user_agent_cell(app: Any) -> _SenderCell:
    """This node's user agent cell as the source of an unbound sender's copy (I7a)."""

    agent = local_user_agent(app.agents.list(), str(getattr(app, "owner", "") or ""))
    if agent is None:
        return _SenderCell(_NO_USER_AGENT)
    cell = _lookup_cell(app, agent.cell_id)
    if cell is None or cell.kind != "agent" or cell.retired:
        return _SenderCell(_UNAVAILABLE)
    try:
        structure = parse_structure(cell)
    except Exception:  # noqa: BLE001 - an unparsable cell is an unknown binding
        return _SenderCell(_UNAVAILABLE)
    if any(member.role != ADAPTER_ROLE for member in structure.members):
        return _SenderCell(_UNAVAILABLE)
    return _SenderCell(_USER_AGENT, cell.cell_id, structure)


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
    _NO_USER_AGENT: ("no-user-agent-target", ipc_errors.TARGET_UNRESOLVED),
    _ADAPTER_SENDER: ("sender-is-adapter", ipc_errors.TARGET_UNRESOLVED),
}


def _cell_copy(
    app: Any,
    sender_cell: _SenderCell,
    *,
    owner: str,
    target_key: str,
    message_id: str,
    source: str,
    text: str,
    conversation: str,
    resources: tuple[RouteResource, ...] = (),
) -> tuple[tuple[PushOutcome, ...], str | None, bool, str | None]:
    """Push the owner's copy to the targets of the cell that decides it.

    Returns the per-target outcomes, the ``pushSkipped`` reason when there
    was no target, and the folded ``(pushed, pushCode)``.
    """

    observe_user_request(app, "send", UserDeliveryRequest(
        message_id=message_id, idempotency_key=target_key, owner=owner,
        sender=source, message=text, conversation_id=conversation,
    ))
    targets, skipped, failure = _copy_targets_for_cell(sender_cell)
    if skipped is not None:
        return (), skipped, False, failure
    outcomes = push_user_copy(
        app, cell_id=sender_cell.cell_id, targets=targets,
        text=text, sender=source, target_key=target_key, resources=resources,
    )
    pushed, code = fold_outcomes(outcomes)
    return outcomes, None, pushed, code


def _copy_targets_for_cell(cell: _SenderCell) -> tuple[tuple[CopyTarget, ...], str | None, str | None]:
    if cell.kind != _USER_AGENT:
        return _sender_copy_targets(cell)
    assert cell.structure is not None and cell.cell_id is not None
    targets = cell_push_targets(cell.structure)
    if not targets:
        return (), "no-user-agent-target", ipc_errors.TARGET_UNRESOLVED
    return _copy_targets(cell.structure, targets), None, None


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


def push_owner_copy(app: Any, request: UserDeliveryRequest) -> UserDeliveryResult | None:
    """Post another owner's message to this node's user agent cell (contract section 4).

    None when the user agent cell names no target (the receiver answers
    ``TARGET_UNRESOLVED``).  Never raises for one target: any sent is
    accepted, none sent with an unknown outcome is ``USER_DELIVERY_FAILED``
    that may have arrived (the receiver records it, so it is not attempted
    again), and the rest is a refusal that was definitely not sent.  An
    unexpected error is ``USER_DELIVERY_FAILED`` that may have arrived, so it
    is recorded and never posted again.
    """

    if is_user_id_segment(request.owner):
        return incoming.push_owner_copy(app, request)
    if not request.owner or request.owner != app.owner or not app._legacy_delivery_allowed():
        return None

    try:
        return _push_owner_copy(app, request)
    except Exception as error:
        _log_user_push(
            app, message_id=request.message_id, conversation=request.conversation_id,
            source=request.sender, target=canonical_user_uri(request.owner), pushed=False,
            code=ipc_errors.USER_DELIVERY_FAILED, skipped=None, outcomes=None,
            error_type=type(error).__name__,
        )
        return UserDeliveryResult(
            message_id=request.message_id, accepted=False,
            code=ipc_errors.USER_DELIVERY_FAILED,
            message="the push on the receiving node failed unexpectedly; it is not attempted again",
            definitely_not_sent=False,
        )


def accepts_owner_copy(app: Any, owner: str) -> bool:
    """Whether this node accepts another node's hand-off for *owner* (S3c).

    The wire answer stays silent when it does not; an own-owner refusal
    because the user agent cell cannot be read is logged as
    ``user-delivery.not-accepted`` so the sender's timeout has a cause on
    this node.
    """

    if isinstance(owner, str) and is_user_id_segment(owner):
        return incoming.accepts_owner_copy(app, owner)
    if not owner or owner != getattr(app, "owner", None) or not app._legacy_delivery_allowed():
        return False
    try:
        source = _user_agent_cell(app)
    except Exception as error:  # noqa: BLE001 - an unreadable cell never accepts
        _log_not_accepted(app, owner, type(error).__name__)
        return False
    if source.kind == _UNAVAILABLE:
        _log_not_accepted(app, owner, None)
    if source.kind != _USER_AGENT or source.structure is None:
        return False
    return bool(cell_push_targets(source.structure))


def _log_not_accepted(app: Any, owner: str, error_type: str | None) -> None:
    app._log(
        "warn", "user-delivery", "user-delivery.not-accepted",
        owner=owner, reason="cell-unavailable",
        **({} if error_type is None else {"errorType": error_type}),
    )


def _push_owner_copy(app: Any, request: UserDeliveryRequest) -> UserDeliveryResult | None:
    source = _user_agent_cell(app)
    if source.kind == _UNAVAILABLE:
        return UserDeliveryResult(
            message_id=request.message_id, accepted=False,
            code=ipc_errors.USER_DELIVERY_UNAVAILABLE,
            message="the user agent cell of the receiving node cannot be read",
            definitely_not_sent=True,
        )
    if source.kind != _USER_AGENT or source.structure is None or source.cell_id is None:
        return None
    targets = cell_push_targets(source.structure)
    if not targets:
        return None
    outcomes = push_user_copy(
        app, cell_id=source.cell_id, targets=_copy_targets(source.structure, targets),
        text=request.message, sender=request.sender, target_key=request.idempotency_key,
    )
    pushed, code = fold_outcomes(outcomes)
    _log_user_push(
        app, message_id=request.message_id, conversation=request.conversation_id,
        source=request.sender, target=canonical_user_uri(request.owner), pushed=pushed,
        code=code, skipped=None, outcomes=outcomes,
    )
    if pushed:
        native = next((nid for item in outcomes for nid in item.native_message_ids), None)
        return UserDeliveryResult(
            message_id=request.message_id, accepted=True, native_message_id=native,
        )
    if code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN:
        return UserDeliveryResult(
            message_id=request.message_id, accepted=False,
            code=ipc_errors.USER_DELIVERY_FAILED,
            message="the push outcome on the receiving node is unknown; it is not attempted again",
            definitely_not_sent=False,
        )
    return UserDeliveryResult(
        message_id=request.message_id, accepted=False, code=code,
        message="no copy was pushed to the user agent cell's chats",
        definitely_not_sent=True,
    )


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


def push_recorded_display_name_message(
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
) -> JsonObject:
    """Push the owner's copy of a queued ``user:`` message (UA2, R2, I3, I7a).

    Returns the fields for the delivery entry: ``pushed`` with ``via``
    (``cell`` or ``user-agent``) and, when some copy was not posted,
    ``pushCode``.  It never raises (A-7): an exception while reading a cell
    or pushing its copy answers ``pushed: false`` with
    ``USER_DELIVERY_UNAVAILABLE`` and ``pushSkipped: cell-unavailable``, and
    its type is logged as ``errorType``.
    """

    owner = UserDeliveryTarget.parse(target).owner
    target_key = f"{operation_id}:{target}"
    error_type: str | None = None
    try:
        copy_source = _copy_source(app, caller.subject, source)
    except Exception as error:  # noqa: BLE001 - A-7: the queued send never fails on its copy
        copy_source, error_type = _SenderCell(_UNAVAILABLE), type(error).__name__
    try:
        outcomes, skipped, pushed, push_code = _cell_copy(
            app, copy_source, owner=owner, target_key=target_key,
            message_id=message_id, source=source, text=text, conversation=conversation,
            resources=resources,
        )
    except Exception as error:  # noqa: BLE001 - A-7: the queued send never fails on its copy
        outcomes, skipped, pushed, push_code = (
            (), "cell-unavailable", False, ipc_errors.USER_DELIVERY_UNAVAILABLE,
        )
        error_type = type(error).__name__
    _log_user_push(
        app, message_id=message_id, conversation=conversation, source=source,
        target=target, pushed=pushed, code=push_code, skipped=skipped, outcomes=outcomes,
        error_type=error_type,
    )
    if not pushed:
        return {"pushed": False, "pushCode": push_code}
    note_user_pushed(app, message_id)
    return {
        "pushed": True, "via": _VIA[copy_source.kind],
        **({"pushCode": push_code} if push_code else {}),
        **_resource_fields(outcomes),
    }


def _original_copy_reply(app, attempts, operation, fingerprint, target, destination, stored):
    if stored is not None:
        return stored
    receiver = app._local_owner_receiver
    if receiver is not None and destination and "selection" in destination:
        receipt = receiver.original_local_copy(target, destination["selection"], operation, fingerprint)
        if receipt is not None:
            return attempts.settle(operation, fingerprint, receipt)
    return {"pushed": False, "pushCode": ipc_errors.SUBMIT_OUTCOME_UNKNOWN}


def push_recorded_uid_message(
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
            return {"pushed": False, "pushCode": ipc_errors.TARGET_UNRESOLVED}
        key = f"{operation_id}:{target}"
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
