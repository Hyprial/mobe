"""The page entry for a paired app: the page's own methods, rules and dispatch.

Decision (owner 2026-12-23, #2429): an app paired with this computer is its user.  The phone
listener verifies the pairing before every call and then uses only the public names here.
What a hello publishes and what a call is checked against is one table, ``_page_catalog``, and
a call is dispatched like the page's own, with the origin of a local caller.  No other remote
entry may use these names: a peer of an organization, plain forwarding and a worker keep theirs.

A call may take the time its method declares.  When that ends, or the app goes away, only the
waiting stops: the work goes on, and its outcome is unknown to the app.  As on the local
socket, a request in ``_CANCELLABLE_REQUESTS`` is told to stop then.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from typing import Any

from mobe.kernel import PageMethod, RequestCancellation, request_cancellation

from ..params import _CANCELLABLE_REQUESTS
from .call import run_page_call
from .sessions import PageSession, PageSessions

UNDECLARED_CALL_SECONDS = 90.0
ANSWER_POLL_SECONDS = 0.1


class PairedCallExpired(TimeoutError):
    """The declared time is over; the call may still be carried out."""


class PairedPeerGone(ConnectionAbortedError):
    """The app closed its connection before the answer; the call goes on."""


class PairedPageMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    owner: str | None
    epoch: str
    open_subscription: Callable[..., AbstractContextManager[Any]]
    _page_table: Callable[..., PageSessions]
    _page_catalog: Callable[..., Mapping[str, PageMethod]]
    _page_handle: Callable[..., Any]

    def open_paired_page(self, binding_id: str) -> PageSession:
        """The session of one connection whose pairing was just verified."""

        return self._page_table().open_paired(binding_id)

    def close_paired_page(self, session: PageSession) -> None:
        self._page_table().end(session)

    def paired_page_methods(self) -> Mapping[str, PageMethod]:
        return self._page_catalog()

    def open_paired_stream(
        self, params: dict[str, Any], /, *, authorize: Callable[[], bool],
    ) -> AbstractContextManager[Any]:
        """The page's live updates, with the notices of changed Agents when they are asked for."""

        return self.open_subscription(params, authorize=authorize, agent_list=True)

    def run_paired_page(
        self, method: PageMethod, params: Mapping[str, Any], *, session: PageSession,
        methods: Mapping[str, PageMethod], entered: Callable[[], None],
        peer_gone: Callable[[], bool] | None = None,
    ) -> Any:
        """Run one call; ``entered`` is told right before the method itself starts."""

        done = threading.Event()
        cancellation = RequestCancellation()
        results: list[Any] = []
        failures: list[BaseException] = []

        def handle(name: str, bound: dict[str, Any]) -> Any:
            if name == method.name:
                entered()
            return self._page_handle({}, name, bound)

        def work() -> None:
            scope = request_cancellation(cancellation) if method.name in _CANCELLABLE_REQUESTS else nullcontext()
            try:
                with scope:
                    results.append(run_page_call(
                        method.name, params, session=session, sessions=self._page_table(), methods=methods,
                        owner=self.owner or None, actor=None, phase="serving", epoch=self.epoch, handle=handle,
                    ))
            except BaseException as error:  # noqa: BLE001 - raised again by the waiting thread
                failures.append(error)
            finally:
                done.set()

        threading.Thread(target=work, name="mobe-paired-page-call", daemon=True).start()
        deadline = time.monotonic() + method.deadline(UNDECLARED_CALL_SECONDS)
        while not done.wait(ANSWER_POLL_SECONDS):
            if time.monotonic() >= deadline:
                cancellation.cancel()
                raise PairedCallExpired(f"{method.name} did not answer in time")
            if peer_gone is not None and peer_gone():
                cancellation.cancel()
                raise PairedPeerGone(f"the app left before {method.name} answered")
        if failures:
            raise failures[0]
        return results[0]


__all__ = ["PairedCallExpired", "PairedPageMixin", "PairedPeerGone"]
