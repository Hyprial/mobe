"""Proxy-aware HTTP access and tailcat binary lookup for daemon operations."""

from .proxy_route import url_opener
from .route_push import push_selected_copy, push_selected_route, selected_route_available, selected_route_snapshot
from .tailcat.binary import TailcatSidecarError, locate_tailcat_sidecar

__all__ = [
    "TailcatSidecarError",
    "locate_tailcat_sidecar",
    "push_selected_copy",
    "push_selected_route",
    "selected_route_available",
    "selected_route_snapshot",
    "url_opener",
]
