"""Daemon subscription admission and injection points for history producers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from functools import partial
from typing import TYPE_CHECKING, Any

from mobe.kernel import (
    DaemonRequestError, canonical_user_uri, ipc_errors, is_cell_id_segment, is_group_id_segment,
    is_user_id_segment, parse_user_uri,
)

from .hub import Subscription, SubscriptionHub

if TYPE_CHECKING:
    from mobe.core.domain.messaging.interface import InboxMessage


def subscription_params(params: object, *, bootstrap: bool = False) -> tuple[str | None, str | None, str | None]:
    allowed = set() if bootstrap else {"from", "conversationId", "directPeer", "agents"}
    if not isinstance(params, Mapping) or set(params) - allowed or not isinstance(params.get("agents", False), bool):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Invalid subscription parameters")
    subject = params.get("from")
    if not bootstrap and (not isinstance(subject, str) or not subject):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Subscription requires an owner")
    document = params.get("conversationId")
    if "conversationId" in params and (
        not isinstance(document, str) or not (is_cell_id_segment(document) or is_group_id_segment(document))
    ):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Invalid conversation document identifier")
    peer = params.get("directPeer")
    if "directPeer" in params and (
        document is not None or not isinstance(peer, str) or not is_user_id_segment(parse_user_uri(peer) or "")
    ):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Invalid direct peer scope")
    return subject, document, peer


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
        self: Any, params: Mapping[str, Any], *, authorize: Callable[[], bool], internal: bool = False,
        agent_list: bool = False,
    ) -> AbstractContextManager[Subscription]:
        """Open from a dedicated transport with an already bound admission callback.

        ``internal`` is set by the local IPC transport alone, from its envelope, for the
        GUI host's own subscription; it selects the separate internal admission class.
        ``agent_list`` says the transport can call ``agent.list`` (local IPC only): the
        ``agents`` frame is sent when that holds and the caller asked with
        ``params.agents``; the mobile stream never passes it (design §A.3, #1543).
        """
        from ..inbox_surface.history.receipts import operator_binding

        owner, document, peer = subscription_params(params)
        assert owner is not None
        binding = None
        reader = None
        direct = None

        def verify() -> None:
            if self.stop_event.is_set():
                raise ipc_errors.DaemonUnavailableError("Daemon is stopping")
            require_authorized(lambda: owner == canonical_user_uri(self.owner) and authorize())
            if binding is not None:
                require_authorized(lambda: operator_binding(self, reader) == binding)

        verify()
        subject = owner
        if document or peer:
            reader = self._history_caller("conversations.history", {"from": owner}, "ipc")
            subject = reader.subject
        if peer:
            if not self._restore_done.is_set() or self._inbox is None:
                raise DaemonRequestError(ipc_errors.DAEMON_NOT_READY, "Conversation discovery unavailable during restore")
            binding = operator_binding(self, reader)
            if binding is None:
                raise self._sender_not_authenticated(subject)
            if binding[0] == peer:
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "A direct peer must be a different user")
            direct = frozenset((binding[0], peer))
        scope = _history_scope(self, subject, document) if document else None

        def verify_document() -> None:
            if document is not None and _history_scope(self, subject, document) != scope:
                raise _denied_document()

        return self._subscriptions.open(
            document=document, direct=direct, root=scope[0] if scope is not None else None, state=self._subscription_state,
            authorize=verify, authorize_document=verify_document, internal=internal,
            agents=agent_list and params.get("agents") is True,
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
            direct = frozenset((message.sender, message.recipient)) if message.direct_user and not message.agent_direct else None
            self._subscriptions.history(document, reset=True, direct=direct)

    def _notify_replicated_history(self: Any, path: str) -> None:
        from mobe.core.domain.messaging.interface import block_path

        document = path.rpartition("/")[2].rpartition(".")[0]
        group = is_group_id_segment(document)
        if (group or is_cell_id_segment(document)) and block_path(document) == path:
            self._subscriptions.history(document, reset=True, membership=group)


def notify_readiness(app: Any) -> None:
    """Readiness owners call this after changing catalog readiness."""
    if (hub := getattr(app, "_subscriptions", None)) is not None:
        hub.readiness_changed()


def notify_agent_directory(app: Any, actor: str | None = None) -> None:
    """The ``AgentDirectoryNotice`` bound to one daemon (#1543); inert until started."""
    if (revision := getattr(app, "_agent_directory", None)) is not None:
        revision.notice(actor)


def start_agent_directory(app: Any) -> None:
    """Create, seed and start the directory revision once restore has completed."""
    from mobe.core.app.composition.agent_directory import AgentDirectoryRevision

    hub = getattr(app, "_subscriptions", None)
    if getattr(app, "_agent_directory", None) is not None or hub is None:
        return
    domains = getattr(app, "_agent_session_domains", None)
    demanded = () if domains is None else (domains.agent.demand_directory,)
    app._agent_directory = AgentDirectoryRevision(app._agent_directory_rows, hub, *demanded)
    notice = partial(notify_agent_directory, app)
    harnesses = getattr(app, "_harnesses", None)
    for owner in (getattr(app, "_agent_session_domains", None), getattr(app, "_restore_policy", None),
                  getattr(getattr(harnesses, "actor", None), "projection", None),
                  getattr(getattr(app, "_routine_service", None), "service", None)):
        if owner is not None:
            owner.directory_notice = notice
    if domains is not None:
        domains.agent.watch_directory(notice, domains.cells.contact_left_ms)
    if callable(bind := getattr(getattr(app, "_state_persistence", None), "bind_directory_notice", None)):
        bind(notice)
    app._agent_directory.start()


def close_agent_directory(app: Any, *, timeout: float) -> None:
    domains = getattr(app, "_agent_session_domains", None)
    if domains is not None and getattr(app, "_agent_directory", None) is not None:
        domains.agent.unwatch_directory()
    if (revision := getattr(app, "_agent_directory", None)) is not None and not revision.close(timeout):
        raise RuntimeError("agent directory revision worker did not stop")


def agent_directory_batch(app: Any) -> AbstractContextManager[None]:
    """One ``agent.reset``: hold notices and bump at most once at the outermost close."""
    revision = getattr(app, "_agent_directory", None)
    return nullcontext() if revision is None else revision.batch()


def notify_history(app: Any, document: str, reset: bool = False, membership: bool = False) -> None:
    if (hub := getattr(app, "_subscriptions", None)) is not None:
        hub.history(document, reset=reset, membership=membership)
