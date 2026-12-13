"""Proxy-aware HTTP access for daemon operations."""

from .proxy_route import url_opener

from .route_push import push_selected_copy, push_selected_route, selected_route_available, selected_route_snapshot

__all__ = ["push_selected_copy", "push_selected_route", "selected_route_available", "selected_route_snapshot", "url_opener"]
