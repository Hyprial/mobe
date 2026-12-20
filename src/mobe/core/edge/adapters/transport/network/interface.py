"""Proxy-aware HTTP access and tailcat binary lookup for daemon operations."""

from .peer_reachability import tcp_probe
from .proxy_route import url_opener
from .route_push import push_selected_copy, push_selected_route, selected_route_available, selected_route_snapshot
from .tailcat import ensure_device_key, verify_tailcat_sidecar
from .tailcat.binary import TailcatSidecarError, locate_tailcat_sidecar

__all__ = [
    "TailcatSidecarError",
    "ensure_device_key",
    "locate_tailcat_sidecar",
    "push_selected_copy",
    "push_selected_route",
    "selected_route_available",
    "selected_route_snapshot",
    "tcp_probe",
    "url_opener",
    "verify_tailcat_sidecar",
]
