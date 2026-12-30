"""message.send: the main authoring flow and the agent-target delivery.

Decision notes:

- The operation, recipient and recipient index determine the message ID across
  reconnects. The user transport uses the operation and recipient as its
  idempotency key. The inbox and optional chat copy share the message ID.

- T1b (CM-PLAN「摘掉调用」, owner ruling 2026-11-19) removed the send-link
  gate from this boundary: no plan is asked, the submit carries no hold,
  and the result reports no ``holdReason``.  What survives lives in
  ``send_receipts.py`` (replay receipts, the conversation stamp, the
  reply-association checks of Δ2).
- Conversation plan slice P2 split this file as a pure move: the ``user:``
  target branch lives in ``inbox_surface/send_targets`` and
  ``message.reply`` in ``inbox_surface/reply``.
- I4b (owner items Q0-a and Q0-d, 2026-11-23): the ``route:`` target branch
  is deleted.  Attachments (``resourcePaths``) are pushed with the owner's
  copy of a send to this node's local user recipient, to the same chats as
  the text; any other target with attachments is ``UNSUPPORTED_TARGET`` and
  attachments with ``replyTo`` are ``INVALID_ARGUMENT``, both before any
  side effect.  The two retired ``ROUTE_RESOURCE*`` codes are gone.
- Conversation plan slice C1 (owner ruling D1/D2): a send without a
  ``conversationId`` belongs to the default conversation of the stored sender
  and the target (``conversations.ids``), no longer to a fresh ``uuid4``.
  Each end is keyed by ``endpoint_key``: an id-form agent by its ``a.`` id
  alone, so the conversation survives a change of its owner or machine
  segment; every other end by its canonical address.
  The id is therefore per target: one send to several targets names one
  default conversation per target, each delivery entry carries its
  ``conversationId``, and the top-level one is the first target's.  An
  explicit id is used verbatim for every target, as before.
- The stored sender is the pair's sender side.
- A replay of one operation names the conversation its first attempt was
  stored in, read from the stored copy (#2762); it falls back to the default
  derived again only when no copy is left.
- The dispatch gate's "this send opens its conversation" stays what it was
  for a send without an id, namely always true: such a send is keyed by its
  operation, never by the default id, which would make only a pair's first
  send ever count as opening.
- The receipts of earlier attempts are read for every target before the first
  submit (#2762): a key reused with other content for any one target, or a
  stored copy that cannot be read, refuses the whole call, so no other target
  receives the refused content.
- The bound UID receives through the local inbox. An optional sender Cell
  copy has its own push receipt. Replaying that send reads its receipt and
  never reposts the text or attachments.
- UA2b item 4: a role on a send naming any ``user:`` target is refused for
  all of them before the loop, whether or not this node holds the user
  agent, so no earlier target of the call is submitted.  Agent targets keep
  their per-target gate inside the loop (an earlier target can already be
  submitted when a later one is refused; unchanged).
- Slice GC3: a send whose ``conversationId`` is a group id leaves this flow
  after the caller, summary and ``replyTo`` checks for
  ``inbox_surface.groups.messages.send_to_group`` (one group document
  entry, nothing queued); ``mentions`` without a group id is refused.
"""

from __future__ import annotations
import json
import time
from functools import partial
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5
from mobe.kernel import DaemonRequestError, DirectSendKey, canonical_user_uri, ipc_errors, is_group_id_segment
from mobe.kernel import message_limits
from mobe.core.domain.messaging.inbox import (
    DeliveryLifecycle,
    InboxAuthorityTimeout,
    InboxAuthorityUnavailable,
    InboxMessage,
)
from mobe.core.domain.messaging.inbox.contracts.summary import check_summary
from mobe.core.runtime.ports.interface import LEGACY_USER_DELIVERY_ABSENT, is_user_target
from mobe.core.domain.messaging.dispatch.admission import dispatch_gate
from mobe.core.app.identity.impl.alias_resolver import AliasSurface
from mobe.core.app.configuration.identity import (
    bound_user_uid,
    classify_target_identity,
    normalize_agent_recipient,
)
from mobe.kernel import (
    TARGET_KIND_AGENT,
    parse_agent_uri,
)
from mobe.core.edge.adapters.transport.network.route_delivery  import (
    RouteDeliveryError,
    parse_route_resources,
)
from mobe.core.edge.api.path_authz import (
    PathPolicy,
    operator_policy,
    session_attachment_policy,
)
from mobe.core.app.application.messaging.delivery.sends import (
    _require_deliverable_send_target,
)
from mobe.core.app.application.messaging.inbox_surface.send_receipts import (
    _SendReceiptsMixin,
)
from mobe.core.app.application.messaging.inbox_surface.send_targets.uid import (
    bound_inbox_target, inbox_route, uid_recipients,
)
from mobe.core.app.application.messaging.inbox_surface.send_targets.user import (
    accepts_owner_copy,
    original_owner_copy,
    push_owner_copy,
    push_recorded_uid_message,
    send_to_user_target,
    user_delivery_request,
)
from mobe.core.domain.cells.user_agent.naming import is_user_agent_target
from mobe.core.domain.cells.user_agent.local_target import (
    USER_TARGET_FACTS,
    canonical_user_end,
)
from mobe.core.app.application.messaging.inbox_surface.reply_reminders import (
    open_requests_by_sender,
)
from mobe.core.app.application.model_binding.waiting import WAITING, message_waits
from mobe.core.app.application.messaging.visibility import (
    _message_origin,
    report_unparsable_platform_created_at,
)
from mobe.core.edge.api.ipc.params import (
    JsonObject,
    _optional_string_param,
    _required_string,
)


def _stamp_conversations(
    deliveries: list[JsonObject], spans: list[tuple[int, str]]
) -> None:
    """Write each target's conversation id onto the entries it appended."""

    ends = [start for start, _ in spans[1:]] + [len(deliveries)]
    for (start, conversation), end in zip(spans, ends, strict=True):
        for entry in deliveries[start:end]:
            entry["conversationId"] = conversation


def _require_sender(app, caller):
    if is_user_agent_target(app.agents, caller.sender):
        raise app._sender_not_authenticated(caller.sender)


def _require_targets(app, caller, targets):
    for target in targets:
        _require_deliverable_send_target(target)
    users = uid_recipients(targets)
    return users


def can_send_message(app, identity, origin, cid, members, peer):
    """Check a fresh send using the authenticated sender and current conversation."""
    try:
        caller = app._authenticated_message_caller(identity, method="message.send", trusted_origin=origin)
        _require_sender(app, caller)
        if is_group_id_segment(cid):
            from .groups import member_id_of
            from .groups.messages import require_group_sender

            require_group_sender(cid, member_id_of(app, caller.sender), members.get)
        else:
            users = _require_targets(app, caller, (canonical_user_end(peer, app.agents),))
            bound_inbox_target(app, users)
    except DaemonRequestError:
        return False
    return True


class _MessageSendMixin(_SendReceiptsMixin):
    """Application cluster mixin; the state owner is DaemonApplication."""

    def _push_owner_copy(self, request: Any) -> Any:
        """Submit a remote user request to its locally admitted receiver."""

        return push_owner_copy(self, request)

    def _original_owner_copy(self, request: Any) -> Any:
        """Recover the original UID copy without another platform post."""
        return original_owner_copy(self, request)

    def _accepts_owner_copy(self, owner: str) -> bool:
        """Whether this node accepts another node's hand-off for *owner* (S3c)."""

        return accepts_owner_copy(self, owner)

    def _status_owns_user_delivery(self, owner: str) -> bool:
        """Whether this node can answer old-operation status for *owner*."""

        from .send_targets.incoming import status_owns_user_delivery

        return status_owns_user_delivery(self, owner)

    def _bound_inbox_uid(self) -> str | None:
        return bound_user_uid(self.mobe_home, self.owner, self.user_id, self.user_issuer)

    def _send_local_user_message(
        self, selection: str, params: JsonObject, *, recorded_message_id: str | None = None,
    ) -> JsonObject:
        """Resolve a local selection before issuing a canonical user send."""
        uid = self._bound_inbox_uid()
        if uid is None or self._local_delivery is None:
            raise DaemonRequestError(ipc_errors.TARGET_UNRESOLVED, "local user inbox is unavailable")
        value = selection.removeprefix("user:") if selection.startswith("user:u.") else selection
        matches = self._alias_resolver.bound_user_candidates(value, owner=self.owner, uid=uid)
        if len(matches) > 1:
            raise DaemonRequestError(ipc_errors.AMBIGUOUS_TARGET, "user selection matches multiple subjects")
        if matches != (uid,):
            raise DaemonRequestError(ipc_errors.TARGET_UNRESOLVED, "user selection has no local bound recipient")
        if "to" in params or is_group_id_segment(str(params.get("conversationId") or "")):
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "local user send requires a single selection")
        target = canonical_user_uri(uid)
        return self.submit_message(
            "message.send", {**params, "to": [target]}, "daemon",
            expected_local_target=target, recorded_message_id=recorded_message_id,
        )

    def _resolve_send_target(self, target: str, *, surface: AliasSurface) -> str:
        deleting_target = getattr(self, "_deleting_agent_target", None)
        deleting = deleting_target(target) if deleting_target is not None else None
        return deleting if deleting is not None else self._resolve_and_validate_input_alias(target, surface=surface)

    def submit_message(
        self, method, params, _trusted_message_origin: str | None = None, *,
        expected_local_target: str | None = None, recorded_message_id: str | None = None,
    ) -> Any:
        caller = self._authenticated_message_caller(
            params,
            method=method,
            trusted_origin=_trusted_message_origin,
        )
        # Validated before any side effect: a refused send does not enter the
        # outbox, register a conversation or reach the dispatch gate.
        from mobe.core.domain.messaging.interface import check_outgoing, posted_block

        summary = check_summary(params.get("summary"), required=True)
        try:
            block = posted_block(params)
        except ValueError as error:
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from error
        metadata = params.get("providerMetadata")
        message_limits.check_lengths(
            ids={
                "from": caller.sender,
                **{name: params.get(name) for name in ("to", "conversationId", "replyTo", "idempotencyKey")},
            },
            names={
                "topic": params.get("topic"),
                "providerMetadata.provider": metadata.get("provider") if isinstance(metadata, dict) else None,
            },
            mentions=params.get("mentions"),
        )
        # README ruling 39: an explicit reply association must name a message
        # id, so a non-string or empty ``replyTo`` is refused before the
        # payload is built (a malformed id could never close a request).
        reply_to = params.get("replyTo")
        if reply_to is not None and (
            not isinstance(reply_to, str) or not reply_to
        ):
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                "replyTo must be a non-empty string naming the request this "
                "message answers; no message was queued or sent",
            )
        _require_sender(self, caller)
        source = caller.sender
        alias_surface = {
            "adapter": AliasSurface.ADAPTER,
            "daemon": AliasSurface.DAEMON,
            "operator": AliasSurface.CLI,
            "session": AliasSurface.MCP,
        }[caller.via]
        if is_group_id_segment(str(params.get("conversationId") or "")):
            if recorded_message_id is not None and _trusted_message_origin != "daemon":
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "group message IDs are daemon-owned")
            from .groups.messages import send_to_group

            self._queue_agent_activity(caller.subject)
            return send_to_group(
                self, params, sender=caller.sender, summary=summary, block=block,
                recorded_message_id=recorded_message_id,
            )
        if params.get("mentions") is not None:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT, "mentions are only for a group conversation"
            )
        targets = params.get("to")
        if not isinstance(targets, list) or not targets:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT, "to must be a non-empty array"
            )
        requested_targets = (expected_local_target,) if expected_local_target is not None else tuple(
            canonical_user_end(
                _MessageSendMixin._resolve_send_target(
                    self,
                    normalize_agent_recipient(_required_string(target, "to item")),
                    surface=alias_surface,
                ),
                self.agents,
            )
            for target in targets
        )
        key = params.get("idempotencyKey")
        for index, target in enumerate(requested_targets):
            if key:
                message_limits.check_derived_id("idempotencyKey", key, added=f":{target}:{index}")
            else:
                message_limits.check_derived_id("to", target, added=f"{uuid4()}::{index}")
        user_targets = _require_targets(self, caller, requested_targets)
        if params.get("role") is not None:
            for target in user_targets:
                dispatch_gate(target=target, capabilities=USER_TARGET_FACTS,
                              role=params["role"], emit=self._log, source="message.send")
        local_target = bound_inbox_target(self, user_targets)
        if expected_local_target is not None and local_target != expected_local_target:
            raise DaemonRequestError(ipc_errors.TARGET_UNRESOLVED, "local user binding changed")
        raw_resources = params.get("resourcePaths")
        if isinstance(raw_resources, list) and raw_resources:
            if params.get("replyTo") is not None:
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    "attachments are not sent on a replyTo/harness_reply path; "
                    "no text or attachment was sent",
                )
            unsupported = [target for target in requested_targets if target != local_target]
            if unsupported:
                raise DaemonRequestError(
                    ipc_errors.UNSUPPORTED_TARGET,
                    "attachments are pushed only to this node's bound user UID, "
                    f"not to {unsupported[0]!r}; no message was queued or sent",
                    {"target": unsupported[0]},
                )
        try:
            resources = parse_route_resources(
                raw_resources,
                self._attachment_policy(caller, _trusted_message_origin)
                if isinstance(raw_resources, list) and raw_resources
                else None,
            )
        except RouteDeliveryError as error:
            raise DaemonRequestError(error.code, str(error), error.data) from error
        agent_direct = caller.via != "adapter" and parse_agent_uri(source) is not None and any(
            target != local_target for target in user_targets
        )
        operation_key = params.get("idempotencyKey")
        if agent_direct:
            from ..direct_users.peer import agent_author

            if reply_to is not None:
                raise DaemonRequestError(ipc_errors.MESSAGE_REPLY_UNAVAILABLE, "reply from the original request")
            source = agent_author(self, caller)
            if "idempotencyKey" in params and (not isinstance(operation_key, str) or not operation_key.strip()):
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "idempotencyKey must be a nonblank string")
        text = _required_string(params.get("message"), "message")
        self._queue_agent_activity(caller.subject)
        reply_to = self._link_reply_to_param(params.get("replyTo"))
        sender_open_id = (
            metadata.get("senderId")
            if isinstance(metadata, dict)
            and isinstance(metadata.get("senderId"), str)
            else None
        )
        # Where this message came from, in the reporting adapter's words.  The
        # adapter already knows and says so -- Lark parses ``chat_type``
        # off the event and sends it in "providerMetadata" -- but only
        # ``senderId`` was ever read, so the value arrived and was dropped
        # before storage.  A reader could not then tell a group from a
        # direct message: Feishu uses the same ``oc_`` prefix for both, so
        # nothing else in the row distinguishes them.
        origin = _message_origin(
            metadata,
            on_unparsable=lambda raw: report_unparsable_platform_created_at(
                raw, log=self._log, now_ms=int(time.time() * 1000)
            ),
        ) or {}
        origin["via"] = caller.via
        from mobe.core.domain.messaging.conversations.ids import (
            default_conversation_id,
            endpoint_key,
        )

        explicit_conversation = (
            str(params["conversationId"]) if params.get("conversationId") else None
        )
        operation_id = str(operation_key or uuid4())

        def default_conversation(sender: str, recipient: str) -> str:
            return default_conversation_id(endpoint_key(sender), endpoint_key(recipient))

        legacy_message_ids = tuple(
            str(uuid5(NAMESPACE_URL, f"mobe:send:{operation_id}:{target}:{index}"))
            for index, target in enumerate(requested_targets)
        )
        content = {
            "text": text, "summary": summary, "conversation_id": explicit_conversation,
            "default_conversation": default_conversation,
            "reply_to": reply_to, "topic": params.get("topic"), "block": block,
        }
        keyed = recorded_message_id is not None or DirectSendKey.given_by_caller(operation_key)
        replays: list[JsonObject | None] = []
        for target, legacy_message_id in zip(requested_targets, legacy_message_ids, strict=True):
            replay_id = None
            if target == local_target or classify_target_identity(target) == TARGET_KIND_AGENT:
                replay_id = recorded_message_id or legacy_message_id
            elif agent_direct and (operation_key or recorded_message_id is not None):
                replay_id = legacy_message_id
            replays.append(
                None if replay_id is None
                else self._replay_delivery(replay_id, target=target, content=content, keyed=keyed)
            )
        conversations = tuple(
            (replay or {}).get("conversationId")
            or explicit_conversation
            or default_conversation(source, target)
            for target, replay in zip(requested_targets, replays, strict=True)
        )
        body: JsonObject = {
            "message": text,
            **block,
            "topic": params.get("topic"),
            **({"replyTo": reply_to} if reply_to else {}),
        }
        for index, (target, conversation) in enumerate(zip(requested_targets, conversations, strict=True)):
            check_outgoing(InboxMessage(
                message_id=recorded_message_id or legacy_message_ids[index],
                conversation_id=conversation,
                sender=source,
                recipient=target,
                payload=json.dumps({**body, "origin": origin}, separators=(",", ":")).encode(),
                intent="reply" if reply_to else "request",
                lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
                idempotency_key=f"{operation_id}:{target}:{index}",
                created_at_ms=0,
                summary=summary,
            ))
        gate_conversation = explicit_conversation or f"operation:{operation_id}"
        # Gate condition (a) (spec-dispatch-gate-classifier-2026-09-04):
        # only a send that OPENS its conversation can dispatch; later
        # sends under the same conversationId are answers/updates inside
        # it.  Keyed by the establishing operation id so an idempotent
        # replay of the opening send still counts as opening, while a
        # different send reusing the id does not.
        diagnostics = self._dispatch_diagnostics
        if diagnostics is None:
            with self._dispatch_without_pac_lock:
                establisher = self._dispatch_gate_conversations.get(gate_conversation)
                conversation_is_new = (
                    establisher is None or establisher == operation_id
                )
                if establisher is None:
                    self._dispatch_gate_conversations[gate_conversation] = operation_id
        else:
            try:
                conversation_is_new = diagnostics.open_conversation(
                    gate_conversation, operation_id
                )
            except TimeoutError as error:
                raise ipc_errors.DaemonUnavailableError(
                    "dispatch diagnostic authority is overloaded",
                ) from error
        deliveries: list[JsonObject] = []
        # Optional advisory read (WP7 §2.5): which requests from these
        # targets are still unanswered.  It never blocks the send -- a
        # reminder read is not part of the delivery decision -- and a
        # failing reminder authority is reported, not raised.
        open_requests: dict[str, tuple[str, ...]] = {}
        if reply_to is None:
            request_senders = requested_targets
            if request_senders:
                try:
                    open_requests = open_requests_by_sender(
                        self._inbox,
                        recipient=source,
                        senders=request_senders,
                    )
                except (
                    InboxAuthorityUnavailable,
                    InboxAuthorityTimeout,
                ) as error:
                    self._log(
                        "warn",
                        "daemon",
                        "send.open_requests_unavailable",
                        sender=source,
                        error=type(error).__name__,
                    )
        direct_pins = {}
        if agent_direct:
            from ..direct_users.peer import recipient_pin

            for target in user_targets:
                if target != local_target:
                    direct_pins[target] = recipient_pin(self, target, agent=source)
            if source != caller.sender:
                self._fence_live_principal_session(caller.subject, params)
                if self._entry_member_agent(caller.sender) != source:
                    raise self._sender_not_authenticated(caller.sender)
        elif user_targets and source.startswith("user:"):
            from ..direct_users.peer import recipient_pin

            if source != local_target:
                raise DaemonRequestError(ipc_errors.TARGET_UNRESOLVED, "local user binding changed")
            for target, conversation in zip(requested_targets, conversations, strict=True):
                if target in user_targets and target != source:
                    if caller.via != "operator":
                        raise DaemonRequestError(ipc_errors.TARGET_UNRESOLVED, "direct user requires a bound sender")
                    origin_route = self._inbox.direct_origin(sender=target, recipient=source, conversation=conversation)
                    direct_pins[target] = recipient_pin(self, target, origin=origin_route)
        from .shared_files import send_to_file

        filed = send_to_file(
            self, source=source, targets=requested_targets, params=params, block=block,
            text=text, operation=operation_id, reply_to=reply_to,
        )
        if filed is not None:
            return filed
        spans: list[tuple[int, str]] = []
        for index, target in enumerate(requested_targets):
            _require_deliverable_send_target(target)
            conversation = conversations[index]
            spans.append((len(deliveries), conversation))
            target_key = f"{operation_id}:{target}"
            agent_key = f"{target_key}:{index}"
            legacy_message_id = legacy_message_ids[index]
            message_id = recorded_message_id or legacy_message_id
            request = None
            direct_pin = direct_pins.get(target)
            if direct_pin is not None and agent_direct and (operation_key or recorded_message_id is not None):
                legacy_replay = replays[index]
                if legacy_replay is not None:
                    deliveries.append(legacy_replay)
                    continue
                legacy_request = user_delivery_request(
                    target, message_id=legacy_message_id, target_key=target_key,
                    source=source, text=text, conversation=conversation,
                )
                legacy_receipt = getattr(self._user_delivery, "legacy_receipt", None)
                if callable(legacy_receipt) and (
                    recorded_message_id is not None or not isinstance(operation_key, DirectSendKey)
                ):
                    previous = legacy_receipt(legacy_request)
                    if previous is not None and previous.code != LEGACY_USER_DELIVERY_ABSENT:
                        deliveries.append({
                            "target": target,
                            "messageId": legacy_message_id,
                            "accepted": previous.accepted,
                            "queued": False,
                            "duplicate": previous.duplicate,
                            **({"code": previous.code} if previous.code else {}),
                            **({"nativeMessageId": previous.native_message_id} if previous.native_message_id else {}),
                        })
                        continue
            if direct_pin is not None:
                message_id = InboxMessage.direct_request_id(source, agent_key)
            elif is_user_target(target):
                request = user_delivery_request(
                    target, message_id=message_id, target_key=target_key,
                    source=source, text=text, conversation=conversation,
                )
            queued_user = target == local_target or direct_pin is not None
            if request is not None and not queued_user:
                send_to_user_target(self, deliveries, request)
                continue
            if not queued_user and classify_target_identity(target) != TARGET_KIND_AGENT:
                # Unreachable: _require_deliverable_send_target has
                # already rejected every non-deliverable shape.  Kept as
                # a fail-closed guard in case a future address form is
                # added to the classifier without a delivery branch here.
                raise DaemonRequestError(
                    ipc_errors.UNSUPPORTED_TARGET,
                    f"target {target!r} uses an address scheme this build "
                    "cannot deliver; deliverable forms are "
                    "agent:<owner>:<machine>:<agent> and user:<owner>",
                    {"target": target},
                )
            replay = None if direct_pin is not None else replays[index]
            if request is not None:
                push_copy = partial(
                    push_recorded_uid_message, self, request, caller=caller, resources=resources,
                    replay=replay is not None,
                )
            if replay is not None:
                if request is not None and replay["accepted"]:
                    replay.update(push_copy())
                deliveries.append(replay)
                continue
            if queued_user:
                capabilities = USER_TARGET_FACTS
            else:
                self._refuse_deleting_agent(target)
                if reply_to is None and recorded_message_id is None:
                    self._refuse_non_entry_member(
                        target, session_sender=caller.subject if caller.via == "session" else None
                    )
                entity = self.agents.get(target)
                capabilities = entity.capabilities if entity is not None else {}
            dispatch_gate(
                target=target,
                capabilities=capabilities,
                role=params.get("role"),
                first_output_eta=_optional_string_param(params.get("first_output_eta"), "first_output_eta"),
                accepted_text=text,
                human_gates_declared="human_gates" in params,
                emit=self._log,
                source="message.send",
            )
            if reply_to is not None:
                self._validate_reply_association(
                    params,
                    source=source,
                    target=target,
                    reply_to=reply_to,
                    user_queued=queued_user,
                )
            message = InboxMessage(
                message_id=message_id,
                conversation_id=conversation,
                sender=source,
                recipient=target,
                payload=json.dumps(
                    {
                        "message": text,
                        **block,
                        "topic": params.get("topic"),
                        # Ruling 39: the reply association belongs in the
                        # body of a message.send reply too, so the receiver
                        # can close the request's ledger row.
                        **({"replyTo": reply_to} if reply_to else {}),
                        # Absent when the adapter reports no origin: rows
                        # written before this change and messages from an
                        # adapter with no such concept simply lack the key.
                        "origin": {"via": caller.via} if agent_direct and direct_pin is not None else origin,
                    },
                    separators=(",", ":"),
                ).encode(),
                intent="reply" if reply_to else "request",
                lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
                idempotency_key=agent_key,
                reply_device=direct_pin,
                created_at_ms=time.time_ns() // 1_000_000,
                summary=summary,
            )
            thread_id = self._conversation_stamp(source, target)
            if thread_id is not None:
                message = message.with_envelope(thread_id=thread_id)
            self._log(
                "info",
                "daemon",
                "send.received",
                messageId=message.message_id,
                correlationId=message.message_id,
                node="daemon-send",
                conversationId=conversation,
                sender=source,
                target=target,
                **(
                    {"senderOpenId": sender_open_id}
                    if sender_open_id is not None
                    else {}
                ),
            )
            with inbox_route(self, target, bound_target=local_target):
                if direct_pin is not None:
                    from ..direct_users.peer import verify_size

                    verify_size(message, self.node_id)
                    try:
                        result = self._inbox.submit(
                            message, defer_direct=True, correlation_id=f"inbox:direct-submit:{message.message_id}",
                        )
                    except InboxAuthorityUnavailable as error:
                        if not str(error).startswith("SUBMISSION_RECEIPT_CONFLICT"):
                            raise
                        raise DaemonRequestError(
                            ipc_errors.INVALID_ARGUMENT, "direct operation conflicts with prior send",
                        ) from error
                else:
                    result = self._inbox.submit(message)
            if result.accepted and not queued_user:
                self._wake_dormant_agent(target, reason="pending-work")
            # A3 dispatch gate (design-dispatch-always-pac §三②,
            # narrowed by spec-dispatch-gate-classifier-2026-09-04):
            # classify an accepted coordinator→worker send — a dispatch
            # (counted) or a conversation (observable, uncounted).
            # Record-only by spec (先记不拦): nothing here blocks or
            # alters the delivery that just happened.  Only an accepted
            # submission dispatched anything; refusals count nothing.
            if (
                result.accepted
                and self._is_dispatch_candidate(
                    sender=source, recipient=target, intent=message.intent
                )
            ):
                self._classify_dispatch_send(
                    message, conversation_is_new=conversation_is_new
                )
            unresolved = result.queued and self._is_unresolved_local_identity(
                target
            )
            if unresolved:
                # The incident shape: a canonical URI naming THIS node
                # that nothing here claims can never leave the durable
                # queue.  Say so on the wire and in the log instead of
                # the historic accepted/queued silence.
                self._log(
                    "warn",
                    "daemon",
                    "send.target_unresolved",
                    messageId=message.message_id,
                    correlationId=message.message_id,
                    node="daemon-send",
                    conversationId=conversation,
                    sender=source,
                    target=target,
                )
            code = result.code or (
                ipc_errors.TARGET_UNRESOLVED if unresolved else None
            )
            deliveries.append(
                {
                    "target": target,
                    "messageId": message.message_id,
                    "accepted": result.accepted,
                    "queued": result.queued,
                    **(
                        {"openRequestsFrom": list(open_requests[target])}
                        if open_requests.get(target)
                        else {}
                    ),
                    **(
                        {"outcomeKnown": False}
                        if result.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
                        else {}
                    ),
                    **({"code": code} if code else {}),
                    **(
                        push_copy()
                        if request is not None and result.accepted
                        else {}
                    ),
                    # queued=True means neither direct delivery nor a
                    # custody mailbox accepted the message; surface why
                    # instead of letting ok:true mask a silent deferral.
                    **(
                        {
                            "reason": "target-not-visible",
                            "resolutionReason": self._queued_resolution_reason(target),
                        }
                        if result.queued and direct_pin is None
                        and result.code != ipc_errors.SUBMIT_OUTCOME_UNKNOWN
                        else {}
                    ),
                    **(
                        {"reason": WAITING}
                        if result.accepted and not result.queued and message_waits(self, target)
                        else {}
                    ),
                }
            )
        _stamp_conversations(deliveries, spans)
        # The top-level id: the explicit one, else the first target's default.
        conversation = conversations[0]
        merged_requests: list[str] = []
        for target in requested_targets:
            for message_id in open_requests.get(target, ()):
                if message_id not in merged_requests:
                    merged_requests.append(message_id)
        return {
            "ok": all(item["accepted"] for item in deliveries),
            "actingPrincipal": source,
            "operationId": operation_id,
            "conversationId": conversation,
            "deliveries": deliveries,
            **(
                {"openRequestsFrom": merged_requests} if merged_requests else {}
            ),
            **(
                {"replyPathUnavailable": True}
                if self._reply_path_unavailable(source)
                else {}
            ),
            **(
                {"messageId": deliveries[0]["messageId"]}
                if len(deliveries) == 1
                else {}
            ),
        }

    def _attachment_policy(
        self, caller: Any, trusted_origin: str | None
    ) -> PathPolicy | None:
        """Which local files this caller may attach (path_authz rule).

        ``via == "daemon"`` covers two callers: a genuine in-process call
        (no trusted IPC origin) and, while sender authentication only
        observes, an unauthenticated socket claim.  Only the first is
        trusted; the second may attach nothing.
        """

        if caller.via == "operator" or (
            caller.via == "daemon" and trusted_origin in (None, "daemon")
        ):
            return operator_policy(self.mobe_home, state_dir=self.state_dir)
        if caller.via != "session":
            return None
        name = self.agents.local_actor(caller.subject)
        workspace = (
            self.mobe_home / "agents" / name / "workspace"
            if name is not None
            else None
        )
        return session_attachment_policy(
            self.mobe_home,
            actor_name=name,
            workspace=workspace,
            cwd=self._registered_session_cwd(caller.subject),
            state_dir=self.state_dir,
        )

    def _queued_resolution_reason(self, target: str) -> str:
        parsed = parse_agent_uri(target)
        if parsed is None:
            return "no-route"
        node = parsed[1]
        if node != self.node_id and not self._presence.actor_online(node):
            return "node-offline"
        if not self._presence.actor_online(target):
            return "actor-unknown"
        return "no-route"

    def _registered_session_cwd(self, actor: str) -> str | None:
        """The cwd the daemon registered for this actor's harness launch."""

        for spec in self.desired_state.load().harnesses:
            if self._canonical_harness_uri(spec.name, spec) == actor:
                return spec.cwd
        return None
