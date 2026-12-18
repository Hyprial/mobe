"""Daemon subscription admission and injection points for history producers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any

from mobe.kernel import DaemonRequestError, canonical_user_uri, ipc_errors, is_cell_id_segment, is_group_id_segment

from .hub import Subscription, SubscriptionHub

if TYPE_CHECKING:
    from mobe.core.domain.messaging.interface import InboxMessage


def subscription_params(params: object, *, bootstrap: bool = False) -> tuple[str | None, str | None]:
    allowed = set() if bootstrap else {"from", "conversationId"}
    if not isinstance(params, Mapping) or set(params) - allowed:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Invalid subscription parameters")
    subject = params.get("from")
    if not bootstrap and (not isinstance(subject, str) or not subject):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Subscription requires an owner")
    document = params.get("conversationId")
    if "conversationId" in params and (
        not isinstance(document, str) or not (is_cell_id_segment(document) or is_group_id_segment(document))
    ):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Invalid conversation document identifier")
    return subject, document


def require_authorized(authorize: Callable[[], bool]) -> None:
    if not authorize():
        raise DaemonRequestError(ipc_errors.SENDER_NOT_AUTHENTICATED, "Subscription caller is not authenticated")


def _history_scope(app: Any, subject: str, document: str) -> tuple[str, str | None] | None:
    from ..inbox_surface.groups.history import group_history_member
    from ..inbox_surface.history import conversation_authority
    from ..inbox_surface.history.records import record_cell_for

    if not app._restore_done.is_set() or app._inbox is None:
        raise DaemonRequestError(ipc_errors.DAEMON_NOT_READY, "Conversation history is unavailable during restore")
    if is_group_id_segment(document):
        try:
            read, reader = group_history_member(app, subject, document)
        except DaemonRequestError as error:
            if error.code in (ipc_errors.CONVERSATION_NOT_FOUND, ipc_errors.CONVERSATION_NOT_MEMBER):
                raise _denied_document() from None
            raise
        return read.group_id or document, dict(read.state.join_ids).get(reader)
    if any(head.conversation_id == document for head in app._conversation_heads(subject)):
        return None
    recorded, _, available, pending = record_cell_for(
        app, document, keys=app._consumer_read_keys(subject), authority=conversation_authority(app),
    )
    if not recorded or not available or pending:
        raise _denied_document()
    return None


def _denied_document() -> DaemonRequestError:
    return DaemonRequestError(ipc_errors.CONVERSATION_NOT_MEMBER, "Conversation is not available to this caller")


class _SubscriptionMixin:
    _subscriptions: SubscriptionHub

    def open_subscription(
        self: Any, params: Mapping[str, Any], *, authorize: Callable[[], bool],
    ) -> AbstractContextManager[Subscription]:
        """Open from a dedicated transport with an already bound admission callback."""
        owner, document = subscription_params(params)
        assert owner is not None
        caller = {"from": owner}

        def verify() -> None:
            if self.stop_event.is_set():
                raise ipc_errors.DaemonUnavailableError("Daemon is stopping")
            require_authorized(lambda: owner == canonical_user_uri(self.owner) and authorize())

        verify()
        subject = self._history_caller("conversations.history", caller, "ipc").subject if document else owner
        scope = _history_scope(self, subject, document) if document else None

        def verify_document() -> None:
            if document is not None and _history_scope(self, subject, document) != scope:
                raise _denied_document()

        return self._subscriptions.open(
            document=document, root=scope[0] if scope is not None else None, state=self._subscription_state,
            authorize=verify, authorize_document=verify_document,
        )

    def _subscription_state(self: Any) -> tuple[str, str]:
        if not self._restore_done.is_set():
            return self.epoch, "restoring"
        return self.epoch, "reconciled" if self._readiness_first_round.is_set() else "serving"

    def _notify_inbox_history(self: Any, message: InboxMessage) -> None:
        """A queue commit may fall behind a cursor over queue and record rows."""
        from mobe.core.domain.messaging.interface import conversation_cell_id, row_conversation

        from ..inbox_surface.history import _thread_key, conversation_authority

        if is_group_id_segment(message.conversation_id):
            return
        thread, _ = row_conversation(message.sender, message.recipient, message.thread_id, _thread_key(self))
        if thread is not None:
            document = conversation_cell_id(conversation_authority(self), thread, message.conversation_id)
            self._subscriptions.history(document, reset=True)

    def _notify_replicated_history(self: Any, path: str) -> None:
        from mobe.core.domain.messaging.interface import block_path

        document = path.rpartition("/")[2].rpartition(".")[0]
        group = is_group_id_segment(document)
        if (group or is_cell_id_segment(document)) and block_path(document) == path:
            self._subscriptions.history(document, reset=True, membership=group)


def notify_history(app: Any, document: str, reset: bool = False, membership: bool = False) -> None:
    if (hub := getattr(app, "_subscriptions", None)) is not None:
        hub.history(document, reset=reset, membership=membership)
