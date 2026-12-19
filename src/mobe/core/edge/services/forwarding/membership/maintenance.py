# Decision record (W2B-1, 2026-11-21):
# - Removes the POSIX-only hard refusal (H10) and hardcoded dir='/tmp' in
#   TailnetMaintenance._start_controller; uses the system temporary directory
#   and reserves an unused loopback TCP target when loopback_inbound_supported()
#   is True so Go sidecar validateInboundTarget (which requires non-zero port on
#   127.0.0.1) succeeds on Windows without opening any real listener.
# Decision record (core boundary slice 1, 2026-12-19, #1332):
# - Consumes DaemonStateOwnershipFence and FORWARDING_TARGET_ENV from
#   mobe.kernel and daemon_forwarding_environment from the declared
#   mobe.core.edge.services.tailnet public face, removing the core/app imports,
#   and passes it the tailcat sidecar locator from the network adapter face.
"""Offline re-pin: hold daemon ownership until sidecar exit and durable pin commit."""

from __future__ import annotations

from pathlib import Path

from mobe.core.edge.adapters.transport.network.interface import (
    TailcatSidecarError,
    locate_tailcat_sidecar,
)
from mobe.core.edge.services.tailnet import (
    TailnetRepinEngine,
    daemon_forwarding_environment,
)
from mobe.identity import read_device_record
from mobe.kernel import (
    DaemonStateOwnershipFence,
    FORWARDING_TARGET_ENV,
    loopback_inbound_supported,
)
from ..controller import ForwardingSidecarController


class TailnetMaintenance(TailnetRepinEngine):
    def __init__(self, home: Path, state_dir: Path, *, environ=None):
        super().__init__(
            home,
            state_dir,
            environ=environ,
            acquire_fence=lambda target_state: DaemonStateOwnershipFence.acquire(
                target_state, timeout=0.0
            ),
            build_launch_env=lambda target_home, env, node_id: daemon_forwarding_environment(
                target_home,
                env,
                node_id=node_id,
                locate_sidecar=locate_tailcat_sidecar,
                sidecar_error=TailcatSidecarError,
            ),
            target_env_key=FORWARDING_TARGET_ENV,
            read_device=lambda target_home: read_device_record(target_home),
            loopback_supported=lambda: loopback_inbound_supported(),
            controller_from_env=lambda env: ForwardingSidecarController.from_environment(
                env
            ),
        )
