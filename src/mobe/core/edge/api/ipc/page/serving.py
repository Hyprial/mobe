"""The page entry of the full daemon, mixed into its local socket server.

A handshake connection gives its ordinary client slot back, so open windows never take
one from the command line or an Agent; ``PageSessions`` counts them apart.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from mobe import __version__
from mobe.kernel import DaemonRequestError, DirectSendKey, PageMethod, ipc_errors
from mobe.kernel.impl.contracts.daemon.page_access.phase import serving_state, with_state

from ..subscription import same_user_peer
from .call import run_page_call
from .serve import OPEN_METHOD, PAGE_VERSION, hold_window, page_params, page_reply
from .sessions import PageSession, PageSessions


class PageServingMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    _page_sessions: PageSessions | None = None
    _page_methods: tuple[Any, Mapping[str, PageMethod]] | None = None

    def _page_table(self) -> PageSessions:
        with self._ipc_clients_lock:
            if self._page_sessions is None:
                self._page_sessions = PageSessions()
            return self._page_sessions

    def _serve_page(self, connection, line: bytes, request: dict[str, Any], state, send: Callable[[Any], bool]) -> None:
        if request.get("method") == OPEN_METHOD:
            self._serve_page_window(connection, request, state, send)
            return
        with_session = self._page_table()

        def answer(session: PageSession) -> Any:
            name, params = page_params(request, PAGE_VERSION)
            return run_page_call(
                name, params, session=session, sessions=with_session, methods=self._page_catalog(),
                owner=self.owner or None, actor=None, handle=lambda method, bound: self._page_handle(request, method, bound),
            )

        try:
            _require_same_user(state)
            page_params(request, PAGE_VERSION)
            admitted = with_session.call(request["page"])
            session = admitted.__enter__()
        except DaemonRequestError as error:
            send(page_reply(request, PAGE_VERSION, lambda error=error: _raise(error)))
            return
        try:
            response = self._dispatch_ipc_response(
                connection, line, request_id=request.get("id"), method=request["method"],
                peer_pid=state.peer_pid, response_version=PAGE_VERSION,
                handler=lambda: page_reply(request, PAGE_VERSION, lambda: answer(session)),
            )
            if response is not None:
                send(response)
        finally:
            admitted.__exit__(None, None, None)

    def _serve_page_window(self, connection, request: dict[str, Any], state, send: Callable[[Any], bool]) -> None:
        sessions = self._page_table()
        opened: list[PageSession] = []

        def answer() -> dict[str, Any]:
            _require_same_user(state)
            _name, params = page_params(request, 1)
            opened.append(sessions.open(params, daemon_version=__version__))
            return {
                "session": opened[0].id, "compat": params["compat"], "daemonVersion": __version__,
                "phase": "serving", "owner": self.owner or None,
            }

        reply = page_reply(request, 1, answer)
        if not opened:
            send(reply)
            return
        try:
            self._release_page_slot(state)
            if send(reply):
                hold_window(connection, opened[0], sessions, stopping=lambda: self._ipc_closing or self.stop_event.is_set())
        finally:
            sessions.end(opened[0])

    def _release_page_slot(self, state) -> None:
        with self._ipc_clients_lock:
            if state.page:
                return
            state.page = True
        self._ipc_client_slots.release()

    def _page_catalog(self) -> Mapping[str, PageMethod]:
        """The page's methods now; projected again only when a method changed state."""

        from mobe.core.edge.api.request_catalog.daemon.catalog import daemon_catalog_handler

        entries = [
            with_state(entry, serving_state(entry, has_owner=bool(self.owner)))
            for entry in daemon_catalog_handler(self, {})["methods"]
        ]
        key = tuple((entry["name"], entry["state"], entry["callable"], entry["reason"]) for entry in entries)
        cached = self._page_methods
        if cached is None or cached[0] != key:
            cached = (key, PageMethod.from_catalog(entries)[0])
            self._page_methods = cached
        return cached[1]

    def _page_handle(self, request: Mapping[str, Any], method: str, params: dict[str, Any]) -> Any:
        request_id = request.get("id")
        if method == "message.send" and isinstance(request_id, str) and request_id and "idempotencyKey" not in params:
            params = {**params, "idempotencyKey": DirectSendKey.implicit(request_id, request_id)}
        return self._timed_handle(method, params, _trusted_message_origin="ipc")


def _require_same_user(state) -> None:
    if state is None or not same_user_peer(state.subscription_peer):
        raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, "a page needs a same-user local connection")


def _raise(error: Exception) -> Any:
    raise error


__all__ = ["PageServingMixin"]
