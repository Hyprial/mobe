# Decision record (E1 org UUID claim test harness, 2026-12-14):
# - Isolated fake OrgRegistryClaimPort implementing BetterAuth's D1 partial
#   UNIQUE(creator) WHERE type = 'personal' and canonical UUID4 uniqueness
#   without live HTTP calls or real credentials.
# - Isolated per-device OrgApp backed by real OrgFsRuntime (FileStateStore)
#   and FakeMembershipSidecar so directory, ACL, owner-cell, and Tailnet
#   allocations are observed directly.
"""Isolated fake registry port and org app harnesses for E1 UUID claim tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
import threading
from typing import Any
import uuid

from mobe.core.app.composition.tailnet import build_tailnet_service
from mobe.core.domain.cells.kinds.user.device import (
    DeviceRecord,
    address_path,
    write_device_record,
)
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from tests.support.tailnet_membership import FakeMembershipSidecar, key

OWNER = "alice@example"
UID = "11111111-1111-4111-8111-111111111111"
OTHER_UID = "22222222-2222-4222-8222-222222222222"


@dataclass
class FakeOrgRegistryBackend:
    """In-memory fake simulating BetterAuth D1 org-registry table semantics."""

    creator_uid: str = UID
    orgs: dict[str, dict[str, Any]] = field(default_factory=dict)
    personal_winner: dict[str, str] = field(default_factory=dict)
    human_members: set[tuple[str, str]] = field(default_factory=set)
    calls: list[dict[str, Any]] = field(default_factory=list)
    fail_with: Callable[[str, str], BaseException | None] | None = None
    on_claim: Callable[[str, str], None] | None = None
    fail_after_commit: bool = False
    default_join_address: str | None = "mobe-org:v2:fake-winner-hint"
    lock: threading.Lock = field(default_factory=threading.Lock)

    def upsert_member(self, org_id: str, uid: str) -> None:
        from mobe.identity import OrgRegistryUnavailable

        with self.lock:
            row = self.orgs.get(org_id)
            if row is None or (row["type"] == "personal" and row["creator"] != uid):
                raise OrgRegistryUnavailable("organization-not-registered", remote_error="org_not_found")
            self.human_members.add((org_id, uid))

    def claim_org(
        self,
        org_id: str,
        *,
        org_type: str = "group",
        timeout: float | None = None,
    ) -> Any:
        from mobe.identity import (
            OrgRegistryClaimResult,
            OrgRegistryConflict,
            OrgRegistryRecord,
            OrgRegistryUnavailable,
        )

        if self.on_claim is not None:
            self.on_claim(org_id, org_type)
        with self.lock:
            self.calls.append(
                {
                    "org_id": org_id,
                    "org_type": org_type,
                    "timeout": timeout,
                    "thread_id": threading.get_ident(),
                }
            )
            if self.fail_with is not None:
                error = self.fail_with(org_id, org_type)
                if error is not None:
                    raise error
            existing = self.orgs.get(org_id)
            if existing is not None:
                if existing["creator"] != self.creator_uid:
                    raise OrgRegistryConflict(
                        "org-id-conflict",
                        status_code=409,
                        remote_error="org_id_conflict",
                    )
                if existing["type"] != org_type:
                    raise OrgRegistryConflict(
                        "org-type-mismatch",
                        status_code=409,
                        remote_error="org_type_mismatch",
                    )
                return OrgRegistryClaimResult(
                    outcome="existing",
                    org=OrgRegistryRecord(
                        org_id=existing["id"],
                        org_type=existing["type"],
                        creator=existing["creator"],
                        created_at_ms=existing["createdAt"],
                        join_address=existing["joinAddress"],
                    ),
                )
            if org_type == "personal":
                winner_id = self.personal_winner.get(self.creator_uid)
                if winner_id is not None:
                    winner = self.orgs[winner_id]
                    return OrgRegistryClaimResult(
                        outcome="default_exists",
                        org=OrgRegistryRecord(
                            org_id=winner["id"],
                            org_type=winner["type"],
                            creator=winner["creator"],
                            created_at_ms=winner["createdAt"],
                            join_address=winner["joinAddress"],
                        ),
                    )
            row = {
                "id": org_id,
                "type": org_type,
                "creator": self.creator_uid,
                "createdAt": 1734134400000 + len(self.orgs),
                "joinAddress": self.default_join_address if org_type == "personal" else None,
            }
            self.orgs[org_id] = row
            if org_type == "personal":
                self.personal_winner[self.creator_uid] = org_id
            if self.fail_after_commit:
                self.fail_after_commit = False
                raise OrgRegistryUnavailable("timeout")
            return OrgRegistryClaimResult(
                outcome="created",
                org=OrgRegistryRecord(
                    org_id=row["id"],
                    org_type=row["type"],
                    creator=row["creator"],
                    created_at_ms=row["createdAt"],
                    join_address=row["joinAddress"],
                ),
            )


class IsolatedOrgApp:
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
        )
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
