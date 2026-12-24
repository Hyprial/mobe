"""The desktop page's entry on the local socket, shared by both daemon servers."""

from .call import run_page_call
from .serve import OPEN_METHOD, PAGE_VERSION, hold_window, open_window, page_params, page_reply, page_request
from .sessions import MAX_PAGE_SESSIONS, PageSession, PageSessions

__all__ = [
    "MAX_PAGE_SESSIONS",
    "OPEN_METHOD",
    "PAGE_VERSION",
    "PageSession",
    "PageSessions",
    "hold_window",
    "open_window",
    "page_params",
    "page_reply",
    "page_request",
    "run_page_call",
]
