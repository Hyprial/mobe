# Decision record (E1 org UUID claim test harness, 2026-12-14):
# - Isolated fake OrgRegistryClaimPort implementing BetterAuth's D1 partial
#   UNIQUE(creator) WHERE type = 'personal' and canonical UUID4 uniqueness
#   without live HTTP calls or real credentials.
# - Isolated per-device OrgApp backed by real OrgFsRuntime (FileStateStore)
#   and FakeMembershipSidecar so directory, ACL, owner-cell, and Tailnet
#   allocations are observed directly.
"""Isolated fake registry port and org app harnesses for E1 UUID claim tests."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
from pathlib import Path
from typing import Any
import uuid

from mobe.core.app.composition.tailnet import build_tailnet_service
from mobe.core.domain.cells.kinds.user.device import (
    DeviceRecord,
    address_path,
    write_device_record,
)
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from tests.support.org_registry_claim.backend import UID as UID, FakeOrgRegistryBackend as FakeOrgRegistryBackend
from tests.support.tailnet_membership import FakeMembershipSidecar, key
from tests.support.org_keys.service import OrgNetworkApp

OWNER = "alice@example"
OTHER_UID = "22222222-2222-4222-8222-222222222222"


class IsolatedOrgApp(OrgNetworkApp):
    """Minimal isolated daemon application harness with real OrgFsRuntime and fake Tailnet."""

    def __init__(
        self,
        root: Path,
        *,
        node_id: str,
        owner: str = OWNER,
        registry_claim: Any | None = None,
        user_issuer: str = "",
        network_isolated: bool = False,
        actor_host: Any | None = None,
        isolated_unclaimed_fixture: bool = False,
    ) -> None:
        self.mobe_home = root / node_id
        self.mobe_home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.state_dir = self.mobe_home / "state"
        self.node_id = node_id
        self.owner = owner
        self.user_id = UID
        self._org_registry_claim_required = not isolated_unclaimed_fixture
        if not isolated_unclaimed_fixture:
            self.user_issuer = user_issuer
        self.network_isolated = network_isolated
        self._org_registry_claim_port = registry_claim
        self._runtime = OrgFsRuntime(
            self.state_dir,
            node_id=node_id,
            author=f"user:{owner}",
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
        write_device_record(
            self.mobe_home,
            DeviceRecord(
                device_id=node_id,
                owner=owner,
                server_public=key(f"server-{node_id}"),
                client_public=key(f"client-{node_id}"),
            ),
        )
        address_path(self.mobe_home).write_text(
            f"tcp://10.0.0.10:7447#psk-{node_id}",
            encoding="utf-8",
        )
        self._forwarding_supervisor = FakeMembershipSidecar(
            owner=owner, device_id=node_id, now_ms=None
        )
        self._tailnet_service = build_tailnet_service(self)
        self._actor_hosts = actor_host
        self.owner_cell_calls: list[tuple[str, str]] = []
        self.events: list[tuple[str, str, dict[str, Any]]] = []

    def _require_orgfs_runtime(self) -> OrgFsRuntime:
        return self._runtime

    def resolve_cell_runtime(self) -> Any:
        from mobe.core.app.composition.cells import cell_runtime

        return cell_runtime(self)

    def current_cell_runtime(self) -> Any:
        return getattr(self, "_cell_runtime", None)

    def _start_forwarding_supervisor(self) -> None:
        return None

    def _reconcile_forwarding_endpoints(self) -> None:
        return None

    def _await_forwarding_reconcile(
        self, _reason: str, *, timeout: float, **_fields: Any
    ) -> None:
        _ = timeout
        return None

    def _request_forwarding_reconcile(self, _reason: str, **_fields: Any) -> bool:
        return True

    def _forwarding_status_json(self) -> dict[str, Any]:
        return {"policy": "auto", "peers": []}

    def _log(self, level: str, domain: str, event: str, **fields: Any) -> None:
        self.events.append((level, f"{domain}.{event}", fields))

    def tailnet_ids(self) -> set[str]:
        return set(self._forwarding_supervisor.tailnets)

    def space_ids(self) -> set[str]:
        return {space.space_id for space in self._runtime.facade.spaces()}

    def close(self) -> None:
        actors = getattr(self, "_org_cell_actors", None)
        if actors is not None:
            actors.close()
            self._org_cell_actors = None
        cell_runtime = getattr(self, "_cell_runtime", None)
        if cell_runtime is not None and callable(getattr(cell_runtime, "close", None)):
            cell_runtime.close()
            self._cell_runtime = None
        if hasattr(self, "org_request_admission"):
            self.org_request_admission = None
        self._runtime.close()


def canonical_uuid4() -> str:
    return str(uuid.uuid4())
