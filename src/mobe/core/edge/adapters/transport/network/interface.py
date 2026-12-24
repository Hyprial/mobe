"""Proxy-aware HTTP access and tailcat binary lookup for daemon operations."""

from .peer_reachability import tcp_probe
from .proxy_route import url_opener
from .route_delivery import RouteDeliveryError, parse_route_resources
from .route_push import (
    PushFailure, push_selected_copy, push_selected_route, push_to_adapter_route, push_to_route_name,
    selected_route_available, selected_route_snapshot,
)
from .tailcat import ensure_device_key, verify_tailcat_sidecar
from .tailcat.binary import TailcatSidecarError, locate_tailcat_sidecar

__all__ = [
    "PushFailure",
    "RouteDeliveryError",
    "TailcatSidecarError",
    "ensure_device_key",
    "locate_tailcat_sidecar",
    "parse_route_resources",
    "push_selected_copy",
    "push_selected_route",
    "push_to_adapter_route",
    "push_to_route_name",
    "selected_route_available",
    "selected_route_snapshot",
    "tcp_probe",
    "url_opener",
    "verify_tailcat_sidecar",
]
