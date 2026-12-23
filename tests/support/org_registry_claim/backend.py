"""In-process registry double shared by organization tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import threading
from typing import Any

UID = "11111111-1111-4111-8111-111111111111"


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
        from mobe.core.domain.cells.kinds.user.interface import OrgRegistryUnavailable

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
        from mobe.core.domain.cells.kinds.user.interface import (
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
