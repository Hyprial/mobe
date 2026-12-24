"""The desktop page's entry on the local socket, shared by both daemon servers."""

from .sessions import MAX_PAGE_SESSIONS, PageSession, PageSessions

__all__ = ["MAX_PAGE_SESSIONS", "PageSession", "PageSessions"]
