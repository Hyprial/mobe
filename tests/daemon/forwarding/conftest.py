from dataclasses import dataclass
from pathlib import Path

import pytest

from mobe.core.edge.services.forwarding.slots import (
    SLOT_TRANSPORT_ENV,
    slot_endpoints,
)
from mobe.kernel import loopback_inbound_supported


@dataclass(frozen=True)
class ForwardingSlots:
    running: tuple[str, ...]
    before_start: tuple[str, ...]
    initial_tcp_specs: tuple[str, ...] = ()
    resolved_tcp_specs: tuple[str, ...] = ()


@pytest.fixture(params=(
    (pytest.param("native", id=pytest.HIDDEN_PARAM),)
    if loopback_inbound_supported()
    else (pytest.param("native", id=pytest.HIDDEN_PARAM), "tcp")
))
def forwarding_slots(request, monkeypatch, tmp_path: Path) -> ForwardingSlots:
    """Expected endpoints for the two-slot subprocess fixture."""
    if request.param == "native":
        monkeypatch.delenv(SLOT_TRANSPORT_ENV, raising=False)
    else:
        monkeypatch.setenv(SLOT_TRANSPORT_ENV, "tcp")
    if request.param == "tcp" or loopback_inbound_supported():
        return ForwardingSlots(
            running=("tcp/127.0.0.1:51001", "tcp/127.0.0.1:51002"),
            before_start=(),
            initial_tcp_specs=("tcp:127.0.0.1:0", "tcp:127.0.0.1:0"),
            resolved_tcp_specs=("tcp:127.0.0.1:51001", "tcp:127.0.0.1:51002"),
        )
    fixed = slot_endpoints(tmp_path / "home", 2)
    return ForwardingSlots(running=fixed, before_start=fixed)
