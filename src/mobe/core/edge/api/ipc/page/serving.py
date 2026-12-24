"""The page entry of the full daemon, mixed into its local socket server.

A handshake connection gives its ordinary client slot back, so open windows never take
one from the command line or an Agent; ``PageSessions`` counts them apart.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from mobe.kernel import DaemonRequestError, DirectSendKey, PageMethod
from mobe.kernel.impl.contracts.daemon.page_access.phase import serving_state, with_state

from .call import run_page_call
from .serve import OPEN_METHOD, PAGE_VERSION, hold_window, open_window, page_failure, page_params, page_reply
from .sessions import PageSessions

RESTORE_STALL_SECONDS = 120.0


def with_send_key(request_id: Any, method: str, params: dict[str, Any]) -> dict[str, Any]:
    """A message without a key takes the id of its request, for the page and for the CLI."""

    if method == "message.send" and isinstance(request_id, str) and request_id and "idempotencyKey" not in params:
        return {**params, "idempotencyKey": DirectSendKey.implicit(request_id, request_id)}
    return params


class PageServingMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    _page_sessions: PageSessions | None = None
    _page_methods: tuple[Any, Mapping[str, PageMethod]] | None = None
    _restore_started_at: float | None = None
    _restore_thread: threading.Thread | None
    _restore_error: BaseException | None

    def _page_table(self) -> PageSessions:
        with self._ipc_clients_lock:
            if self._page_sessions is None:
                self._page_sessions = PageSessions()
            return self._page_sessions

    def _serve_page(self, connection, line: bytes, request: dict[str, Any], state, send: Callable[[Any], bool]) -> None:
        sessions = self._page_table()
        peer = state.subscription_peer if state is not None else None
        if request.get("method") == OPEN_METHOD:
            session, reply = open_window(request, sessions, peer, phase="serving", owner=self.owner or None)
            if session is None:
                send(reply)
                return
            try:
                self._release_page_slot(state)
                if send(reply):
                    hold_window(connection, session, sessions, stopping=lambda: self._ipc_closing or self.stop_event.is_set())
            finally:
                sessions.end(session)
            return
        try:
            name, params = page_params(request, PAGE_VERSION, peer)
            with sessions.call(request["page"]) as session:
                response = self._dispatch_ipc_response(
                    connection, line, request_id=request.get("id"), method=name,
                    peer_pid=state.peer_pid, response_version=PAGE_VERSION,
                    handler=lambda: page_reply(request, PAGE_VERSION, lambda: run_page_call(
                        name, params, session=session, sessions=sessions, methods=self._page_catalog(),
                        owner=self.owner or None, actor=None, phase="serving", epoch=self.epoch,
                        problem=self._restore_problem(),
                        handle=lambda method, bound: self._page_handle(request, method, bound),
                    )),
                )
                if response is not None:
                    send(response)
        except DaemonRequestError as error:
            send(page_failure(request, PAGE_VERSION, error))

    def _release_page_slot(self, state) -> None:
        with self._ipc_clients_lock:
            if state.page:
                return
            state.page = True
        self._ipc_client_slots.release()

    def _restore_problem(self) -> str | None:
        """Why the restore will not finish by itself; the limit is the one the CLI waits.

        The restore may finish while this looks, and its thread ends right after: whether it
        is complete is therefore asked last.
        """

        thread, started = self._restore_thread, self._restore_started_at
        problem = None
        if self._restore_error is not None or self.stop_event.is_set() or (thread is not None and not thread.is_alive()):
            problem = "RESTORE_FAILED"
        elif started is not None and time.monotonic() - started > RESTORE_STALL_SECONDS:
            problem = "RESTORE_STALLED"
        return None if self.is_restore_complete() else problem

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
        return self._timed_handle(
            method, with_send_key(request.get("id"), method, params), _trusted_message_origin="ipc")


__all__ = ["PageServingMixin"]
