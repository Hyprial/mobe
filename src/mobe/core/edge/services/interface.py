"""Public face of edge services (forwarding and service-connect) shared with daemon composition."""

from __future__ import annotations

from .forwarding.policy import (
    ADMISSION_KEYS,
    ForwardingSidecarError,
    validate_exposure_target,
    validate_peer_key_address,
)
from .forwarding.slots.endpoints import (
    EndpointDiscovery,
    ForwardingController,
    ForwardingEndpointsFactory,
    ForwardingEndpointsPort,
    ForwardingExposureControl,
    TCP_SLOT_GROW_SPEC,
    slot_locator,
)
from .service_connect.models import CatalogEntry, ServiceConnectError

__all__ = [
    "ADMISSION_KEYS",
    "CatalogEntry",
    "EndpointDiscovery",
    "ForwardingController",
    "ForwardingEndpointsFactory",
    "ForwardingEndpointsPort",
    "ForwardingExposureControl",
    "ForwardingSidecarError",
    "ServiceConnectError",
    "TCP_SLOT_GROW_SPEC",
    "slot_locator",
    "validate_exposure_target",
    "validate_peer_key_address",
]
