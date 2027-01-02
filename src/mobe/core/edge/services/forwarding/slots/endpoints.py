"""Forwarding slot locator helpers and fixed-pool endpoint port contracts."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Protocol, runtime_checkable

TCP_SLOT_GROW_SPEC = "tcp:127.0.0.1:0"


def slot_locator(slot_id: str) -> str:
    """The zenoh locator dialing one slot wire id.

    A wire id is what ``map-peer.slot`` names: an absolute socket path
    (unix transport) or ``tcp:127.0.0.1:<port>`` (tcp transport, the
    Windows scheme -- zenoh has no unixsock-stream there).
    """

    if slot_id.startswith("tcp:"):
        return f"tcp/{slot_id[4:]}"
    return f"unixsock-stream/{slot_id}"


@runtime_checkable
class EndpointDiscovery(Protocol):
    """A source of endpoints this node could try to connect to."""

    def list_reachable_endpoints(self) -> tuple[str, ...]:
        """Zenoh endpoint strings, best effort, never raising."""
        ...


@runtime_checkable
class ForwardingController(Protocol):
    """The daemon-owned protocol-v7 sidecar control surface."""

    def status(self) -> tuple[tuple[str, ...], dict[str, str]]: ...

    def map_peer(self, peer: str, address: str, slot: str) -> str: ...

    def unmap_peer(self, peer: str) -> None: ...

    def close(self) -> None: ...


class ForwardingExposureControl(Protocol):
    def expose(
        self,
        exposure: Mapping[str, object],
        *,
        admission: str,
        keys: Sequence[str] = (),
        key_expires_at_ms: Sequence[int] = (),
    ) -> dict[str, object]: ...

    def ensure_exposure(
        self, exposure: Mapping[str, object]
    ) -> dict[str, object] | None: ...

    def unexpose(self, port: int) -> None: ...


@runtime_checkable
class ForwardingEndpointsPort(Protocol):
    """Port implemented by core/app's fixed-slot ForwardingEndpoints backend."""

    exposure_control: ForwardingExposureControl | None

    @property
    def controller(self) -> ForwardingController: ...

    @property
    def slot_mode(self) -> bool: ...

    def list_reachable_endpoints(self) -> tuple[str, ...]: ...

    def slot_locators(self) -> dict[int, str]: ...

    def close(self) -> None: ...


class ForwardingEndpointsFactory(Protocol):
    def __call__(
        self,
        controller: ForwardingController,
        *,
        on_failure: Callable[[str], None] | None = None,
        on_success: Callable[[], None] | None = None,
        slots: Callable[[], tuple[str, ...]] | None = None,
        slot_transport: str = "unix",
        on_slots_reported: Callable[[tuple[str, ...]], None] | None = None,
        exposure_control: ForwardingExposureControl | None = None,
    ) -> ForwardingEndpointsPort: ...
