"""The desktop page's entry on the local socket, shared by both daemon servers."""

from .call import run_page_call
from .sessions import MAX_PAGE_SESSIONS, PageSession, PageSessions

__all__ = ["MAX_PAGE_SESSIONS", "PageSession", "PageSessions", "run_page_call"]
