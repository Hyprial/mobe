"""The page's entry: the desktop window on the local socket, and a verified paired app."""

from .call import bind_page_params, run_page_call
from .paired import PairedCallExpired, PairedPageMixin, PairedPeerGone
from .serve import PAGE_VERSION, hold_window, open_window, opens_window, page_params, page_reply, page_request
from .sessions import PageSession, PageSessions

__all__ = [
    "PAGE_VERSION",
    "PageSession",
    "PageSessions",
    "PairedCallExpired",
    "PairedPageMixin",
    "PairedPeerGone",
    "bind_page_params",
    "hold_window",
    "open_window",
    "opens_window",
    "page_params",
    "page_reply",
    "page_request",
    "run_page_call",
]
