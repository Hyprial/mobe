"""The desktop page's entry on the local socket, shared by both daemon servers."""

from .call import run_page_call
from .serve import PAGE_VERSION, hold_window, open_window, opens_window, page_params, page_reply, page_request
from .sessions import PageSessions

__all__ = [
    "PAGE_VERSION",
    "PageSessions",
    "hold_window",
    "open_window",
    "opens_window",
    "page_params",
    "page_reply",
    "page_request",
    "run_page_call",
]
