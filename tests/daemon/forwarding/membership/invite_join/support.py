# Decision record (tailnet-module-unification slice 2, 2026-12-12):
# - Self-contained synthetic test double for slice 2 invite and join unit tests
#   under tests/daemon/forwarding/membership/invite_join/ without editing
#   existing shared test helpers outside the assigned file scope.
# - Models store-only redemption (no upper-layer callbacks), v3 invitation
#   envelope (unchanged), optional 3-field device-bound invite-create
#   (boundOwner, boundSubject, boundClientPublic), stable operationId receipts,
#   and timeout capture.
"""Synthetic sidecar test double for tailnet slice 2 invite and join tests."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import secrets
import time
from typing import Any

from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.runtime.ports import DeviceKeyMaterial


def synth_key(label: str) -> str:
    """Return a deterministic canonical synthetic nodekey."""
    return "nodekey:" + hashlib.sha256(label.encode("utf-8")).hexdigest()


def synth_member(
    owner: str,
    device_id: str,
    *,
    address: str | None = None,
) -> dict[str, Any]:
    """Build one synthetic member row with distinct master and server keys."""
    server = synth_key("server-" + device_id)
    return {
        "owner": owner,
        "deviceId": device_id,
        "masterPublic": synth_key("master-" + device_id),
        "serverPublic": server,
        "clientPublicByServer": {},
        "address": address if address is not None else f"{server}@127.0.0.1:7447",
        "state": "active",
        "revision": 1,
    }


class StubKeyPort:
    """In-memory TailnetDeviceKeyPort avoiding real home key files."""

    def __init__(
        self,
        *,
        identity: DeviceKeyMaterial | None = None,
        address: str | None = None,
    ) -> None:
        self._identity = identity
        self._address = address

    def read_device_identity(self) -> DeviceKeyMaterial | None:
        return self._identity

    def read_own_address(self) -> str | None:
        return self._address


class StoreOnlySidecarDouble:
    """Synthetic v8 sidecar supporting store-only invite-create and invite-redeem."""

    _REQUIRED = {
        "membership-status": set(),
        "invite-create": {"operationId", "tailnetId", "spaceId", "expiresAtMs"},
        "invite-redeem": {"operationId", "invite"},
        "member-announce": {
            "operationId",
            "tailnetId",
            "address",
            "clientPublicByServer",
        },
    }
    _OPTIONAL = {
        "membership-status": {"tailnetId"},
        "invite-create": {
            "boundOwner",
            "boundSubject",
            "boundClientPublic",
        },
    }

    def __init__(
        self,
        *,
        owner: str = "alice",
        device_id: str = "node-authority",
        now_ms: int = 1_797_100_000_000,
    ) -> None:
        self.local = synth_member(owner, device_id)
        self.now_ms = now_ms
        self.tailnets: dict[str, dict[str, Any]] = {}
        self.receipts: dict[str, tuple[str, dict[str, Any]]] = {}
        self.leases: dict[str, int] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.timeouts: list[tuple[str, float | None]] = []
        self.failures: dict[str, str] = {}
        self.fail_once: dict[str, str] = {}
        self.drop_after_commit: set[str] = set()
        self.on_call: Any = None

    def for_peer(self, owner: str, device_id: str) -> StoreOnlySidecarDouble:
        """Create a peer double sharing authority store state and receipts."""
        peer = StoreOnlySidecarDouble(
            owner=owner,
            device_id=device_id,
            now_ms=self.now_ms,
        )
        peer.tailnets = self.tailnets
        peer.receipts = self.receipts
        return peer

    def seed(
        self,
        tailnet_id: str,
        *,
        members: list[dict[str, Any]] | None = None,
        closed: bool = False,
    ) -> None:
        rows = deepcopy(members if members is not None else [self.local])
        authority = {
            key: self.local[key]
            for key in ("owner", "deviceId", "masterPublic", "serverPublic", "address")
        } | {"controlPort": 7448}
        self.tailnets[tailnet_id] = {
            "tailnetId": tailnet_id,
            "authority": authority,
            "revision": 1,
            "members": {row["deviceId"]: row for row in rows},
            "invites": {},
            "closed": closed,
        }
        self.leases[tailnet_id] = 300

    def key_port(self, *, address: str | None = None) -> StubKeyPort:
        return StubKeyPort(
            identity=DeviceKeyMaterial(
                owner=self.local["owner"],
                device_id=self.local["deviceId"],
                client_public=self.local["masterPublic"],
                server_public=self.local["serverPublic"],
            ),
            address=self.local["address"] if address is None else address,
        )

    @staticmethod
    def _fail(code: str, details: dict[str, Any] | None = None) -> None:
        raise ForwardingSidecarError(
            f"Synthetic sidecar refused with {code}.",
            code=code,
            details=details,
        )

    def _is_authority(self, table: dict[str, Any]) -> bool:
        return table["authority"]["deviceId"] == self.local["deviceId"]

    def membership_request(
        self,
        op: str,
        params: dict[str, Any],
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        self.calls.append((op, deepcopy(params)))
        self.timeouts.append((op, timeout))
        if self.on_call is not None:
            self.on_call(op, params, timeout)
        if op not in self._REQUIRED or not isinstance(params, dict):
            self._fail("BAD_REQUEST")
        keys = set(params)
        required = self._REQUIRED[op]
        optional = self._OPTIONAL.get(op, set())
        if not required <= keys or keys - (required | optional):
            self._fail("BAD_REQUEST")
        if op in self.fail_once:
            self._fail(self.fail_once.pop(op))
        if op in self.failures:
            self._fail(self.failures[op])
        if op == "invite-redeem":
            invite = params["invite"]
            if isinstance(invite, dict):
                table = self.tailnets.get(invite.get("tailnetId"), {})
                stored = table.get("invites", {}).get(invite.get("inviteId"), {})
                if stored.get("peer"):
                    server = table["authority"]["serverPublic"]
                    peer = synth_key(self.local["masterPublic"] + server)
                    if peer != stored["peer"]:
                        self._fail("INVITE_CONSUMED")
        op_id = params.get("operationId")
        normalized = json.dumps(
            [
                op,
                params,
                self.local["owner"],
                self.local["deviceId"],
                self.local["masterPublic"],
            ],
            sort_keys=True,
        )
        if "operationId" in required:
            if not isinstance(op_id, str) or not 0 < len(op_id.encode("utf-8")) <= 128:
                self._fail("BAD_REQUEST")
            if op_id in self.receipts:
                prev_norm, prev_result = self.receipts[op_id]
                if prev_norm != normalized:
                    self._fail("OPERATION_CONFLICT")
                return deepcopy(prev_result)
        result = getattr(self, "_" + op.replace("-", "_"))(params)
        if isinstance(op_id, str):
            self.receipts[op_id] = (normalized, deepcopy(result))
        if op in self.drop_after_commit:
            self.drop_after_commit.remove(op)
            self._fail("AUTHORITY_UNREACHABLE")
        return deepcopy(result)

    def _membership_status(self, params: dict[str, Any]) -> dict[str, Any]:
        wanted = params.get("tailnetId")
        if wanted and wanted not in self.tailnets:
            self._fail("MEMBERSHIP_NOT_INITIALIZED")
        rows: list[dict[str, Any]] = []
        for tid, table in sorted(self.tailnets.items()):
            if wanted and tid != wanted:
                continue
            local = table["members"].get(self.local["deviceId"])
            if local is None:
                continue
            auth = self._is_authority(table)
            lease = None if auth else self.leases.get(tid, 0)
            active = local["state"] == "active" and not table.get("closed")
            ready = active and (auth or (lease or 0) > 0)
            members = [table["members"][k] for k in sorted(table["members"])]
            rows.append(
                {
                    "tailnetId": tid,
                    "role": "authority" if auth else "member",
                    "revision": table["revision"],
                    "authorityDeviceId": table["authority"]["deviceId"],
                    "memberReady": ready,
                    "leaseRemainingSeconds": lease,
                    "activeCount": sum(m["state"] == "active" for m in members),
                    "tombstoneCount": sum(m["state"] == "tombstone" for m in members),
                    "code": None if ready else "MEMBERSHIP_LEASE_EXPIRED",
                    "members": members,
                }
            )
        return {
            "readiness": {
                "sidecar": True,
                "control": True,
                "member": any(r["memberReady"] for r in rows),
            },
            "tailnets": rows,
        }

    def _invite_create(self, params: dict[str, Any]) -> dict[str, Any]:
        tid = params["tailnetId"]
        table = self.tailnets.get(tid)
        if table is None:
            self._fail("MEMBERSHIP_NOT_INITIALIZED")
        if table.get("closed"):
            self._fail("MEMBER_REVOKED")
        if not self._is_authority(table):
            self._fail("AUTHORITY_REQUIRED")
        bound_keys = (
            "boundOwner",
            "boundSubject",
            "boundClientPublic",
        )
        present = [key for key in bound_keys if key in params]
        if present and len(present) != 3:
            self._fail("BAD_REQUEST")
        now = self.now_ms if self.now_ms is not None else int(time.time() * 1000)
        if not now < params["expiresAtMs"] <= now + 3_600_000:
            self._fail("INVITE_EXPIRED")
        invite_v3 = {
            "version": 3,
            "tailnetId": tid,
            "authority": deepcopy(table["authority"]),
            "inviteId": secrets.token_hex(16),
            "token": secrets.token_urlsafe(24),
            "expiresAtMs": params["expiresAtMs"],
        }
        table["invites"][invite_v3["inviteId"]] = {
            "invite": deepcopy(invite_v3),
            "spaceId": params["spaceId"],
            "boundOwner": params.get("boundOwner"),
            "boundSubject": params.get("boundSubject"),
            "boundClientPublic": params.get("boundClientPublic"),
            "deviceId": "",
            "peer": "",
        }
        return {"invite": invite_v3}

    def _invite_redeem(self, params: dict[str, Any]) -> dict[str, Any]:
        invite = params["invite"]
        if not isinstance(invite, dict):
            self._fail("BAD_REQUEST")
        if invite.get("version") != 3:
            self._fail("INVITE_VERSION_UNSUPPORTED")
        now = self.now_ms if self.now_ms is not None else int(time.time() * 1000)
        if invite.get("expiresAtMs", 0) <= now:
            self._fail("INVITE_EXPIRED")
        tid = invite.get("tailnetId")
        table = self.tailnets.get(tid)
        if table is None:
            self._fail("MEMBERSHIP_NOT_INITIALIZED")
        if table.get("closed"):
            self._fail("MEMBER_REVOKED")
        stored = table["invites"].get(invite.get("inviteId"))
        if stored is None or stored["invite"] != invite:
            self._fail("INVITE_INVALID")
        server = table["authority"]["serverPublic"]
        peer = synth_key(self.local["masterPublic"] + server)
        if stored["boundOwner"] is not None:
            if (
                self.local["owner"] != stored["boundOwner"]
                or peer != stored["boundClientPublic"]
            ):
                self._fail("INVITE_INVALID")
        if stored["deviceId"] and stored["deviceId"] != self.local["deviceId"]:
            self._fail("INVITE_CONSUMED")
        if stored["peer"] and stored["peer"] != peer:
            self._fail("INVITE_CONSUMED")
        if not stored["deviceId"]:
            stored["deviceId"] = self.local["deviceId"]
            stored["peer"] = peer
            table["revision"] += 1
            row = deepcopy(self.local)
            row["revision"] = table["revision"]
            row["clientPublicByServer"] = {server: peer}
            table["members"][row["deviceId"]] = row
        self.leases[tid] = 300
        members = [table["members"][k] for k in sorted(table["members"])]
        return {
            "tailnetId": tid,
            "authority": deepcopy(table["authority"]),
            "revision": table["revision"],
            "members": members,
            "leaseSeconds": 300,
            "deviceId": self.local["deviceId"],
        }

    def _member_announce(self, params: dict[str, Any]) -> dict[str, Any]:
        tid = params["tailnetId"]
        table = self.tailnets.get(tid)
        if table is None:
            self._fail("MEMBERSHIP_NOT_INITIALIZED")
        if table.get("closed"):
            self._fail("MEMBER_REVOKED")
        row = table["members"].get(self.local["deviceId"])
        if row is None:
            self._fail("MEMBER_UNKNOWN")
        if row["state"] != "active":
            self._fail("MEMBER_REVOKED")
        if row["address"] != params["address"]:
            table["revision"] += 1
            row["address"] = params["address"]
            row["revision"] = table["revision"]
        return {"tailnetId": tid, "revision": table["revision"], "member": deepcopy(row)}
