"""The page entry of the ownerless daemon, mixed into its wire host.

A page call becomes the ordinary request of this host once the page rules accepted it, so
the sign-in commit, the armed action after a reply and an unacknowledged initialize keep
their one implementation.

An open window gives its client slot back and is not joined when the listener closes: the
hand-over to the serving daemon must not wait for it.  The window ends itself on the host's
outcome, after the calls it admitted were answered, or is reaped by ``close``.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from mobe import __version__
from mobe.core.edge.api.interface import (
    OPEN_METHOD, PAGE_VERSION, PageSession, PageSessions, hold_window, page_params, page_reply,
    run_page_call, same_user_peer,
)
from mobe.kernel import DaemonRequestError, LocalIpcPeer, LocalIpcStream, PageMethod, ipc_errors
from mobe.kernel.impl.contracts.daemon.page_access.phase import bootstrap_state, with_state


class PageBootstrapMixin:
    """State owner: ``BootstrapWireHost``."""

    page_sessions: PageSessions
    _windows: set[threading.Thread]

    def _serve_page(self, connection: LocalIpcStream, request: dict[str, Any], peer: LocalIpcPeer) -> Any:
        """Serve a window until it ends and return ``None``, or return the reply of one call."""

        if request.get("method") == OPEN_METHOD:
            return self._serve_page_window(connection, request, peer)
        replies: list[Any] = []

        def handle(name: str, params: dict[str, Any]) -> Any:
            line = json.dumps({"version": 1, "id": request.get("id"), "method": name, "params": params})
            reply = self._respond(line.encode(), peer=peer)
            replies.append(reply)
            answer = json.loads(reply.frame)
            if "error" in answer:
                failure = answer["error"]
                raise DaemonRequestError(failure["code"], failure["message"], failure.get("data"))
            return answer["result"]

        def answer() -> Any:
            if not same_user_peer(peer):
                raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, "a page needs a same-user local connection")
            name, params = page_params(request, PAGE_VERSION)
            with self.page_sessions.call(request["page"]) as session:
                return run_page_call(
                    name, params, session=session, sessions=self.page_sessions, methods=self._page_catalog(),
                    owner=None, actor=None, handle=handle,
                )

        frame = self._encode(page_reply(request, PAGE_VERSION, answer))
        if not replies:
            return self._plain_reply(frame)
        armed = [reply for reply in replies if reply.after is not None or reply.unacknowledged is not None]
        return replace((armed or replies)[-1], frame=frame)

    def _serve_page_window(self, connection: LocalIpcStream, request: dict[str, Any], peer: LocalIpcPeer) -> None:
        opened: list[PageSession] = []

        def answer() -> dict[str, Any]:
            if not same_user_peer(peer):
                raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, "a page needs a same-user local connection")
            _name, params = page_params(request, 1)
            opened.append(self.page_sessions.open(params, daemon_version=__version__))
            return {
                "session": opened[0].id, "compat": params["compat"], "daemonVersion": __version__,
                "phase": "bootstrap", "owner": None,
            }

        frame = self._encode(page_reply(request, 1, answer))
        if not opened:
            self._write(connection, frame)
            return
        with self._state_lock:
            self._windows.add(threading.current_thread())
        self._slots.release()
        try:
            if self._write(connection, frame):
                hold_window(
                    connection, opened[0], self.page_sessions,
                    stopping=lambda: self._outcome is not None or self._leaving(),
                )
        finally:
            self.page_sessions.end(opened[0])

    def _page_catalog(self) -> Mapping[str, PageMethod]:
        entries = self._dispatcher.catalog()["methods"]
        return PageMethod.from_catalog([with_state(entry, bootstrap_state(entry)) for entry in entries])[0]


__all__ = ["PageBootstrapMixin"]
