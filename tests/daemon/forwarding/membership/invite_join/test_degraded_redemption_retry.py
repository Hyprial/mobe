# Decision record (tailnet-module-unification slice 2, 2026-12-12):
# - Fail-first unit tests for TailnetService.retry_degraded_redemption covering
#   bounded backoff window, transient/unexpected/permanent error handling,
#   zero-disk-read short-circuit on stale records, completion logging, and
#   promotion of other stale receipts without upward app references.
"""Focused tests for TailnetService degraded redemption retry."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mobe.core.edge.services.forwarding.membership.settings import durable_json_write
from mobe.core.edge.services.tailnet import (
    TailnetService,
    degraded_redemption_path,
    read_degraded_redemption,
    receipt_path,
    record_degraded_redemption,
)
from mobe.core.runtime.ports import InviteGrant, Op, RootSpace

from .support import StoreOnlySidecarDouble


def _seed_pending(home: Path, invite: dict[str, Any], *, last_error: str | None = None) -> None:
    tid = invite["tailnetId"]
    payload: dict[str, Any] = {
        "state": "pending",
        "params": {"tailnetId": tid, "authority": invite["authority"]},
        "redemption": {"operationId": "redeem-" + invite["inviteId"], "invite": invite},
        "diagnostics": {"source": "invite-v3"},
    }
    if last_error is not None:
        payload["lastError"] = {"code": last_error, "at": "2026-12-12T00:00:00+00:00"}
    durable_json_write(receipt_path(home, tid), payload)


def _force_due(home: Path) -> None:
    record = read_degraded_redemption(home)
    assert record is not None
    record["nextAttemptAtMs"] = 0
    durable_json_write(degraded_redemption_path(home), record)


def test_retry_degraded_redemption_backoff_and_completion(tmp_path: Path) -> None:
    authority = StoreOnlySidecarDouble(owner="alice", device_id="node-a")
    authority.seed("space-root")
    auth_service = TailnetService(
        home=tmp_path / "auth",
        rpc=authority.membership_request,
        keys=authority.key_port(),
    )
    target = auth_service.bind(RootSpace(space_id="space-root"))
    invite = auth_service.invite(
        target,
        InviteGrant(space_id="space-root", expires_at_ms=authority.now_ms + 600_000),
        Op(operation_id="issue-retry-1"),
    ).to_dict()["invite"]

    peer = authority.for_peer(owner="bob", device_id="node-b")
    home = tmp_path / "bob"
    _seed_pending(home, invite)
    record_degraded_redemption(
        home,
        tailnet_id="space-root",
        invite_id=invite["inviteId"],
        code="AUTHORITY_UNREACHABLE",
        error="offline",
    )

    events: list[tuple[str, str, str, dict[str, Any]]] = []
    service = TailnetService(
        home=home,
        rpc=peer.membership_request,
        keys=peer.key_port(),
        logger=lambda level, domain, event, **fields: events.append(
            (level, domain, event, fields)
        ),
    )

    assert service.retry_degraded_redemption(now_ms=1) is False
    assert peer.calls == []

    _force_due(home)
    peer.fail_once["invite-redeem"] = "AUTHORITY_UNREACHABLE"
    assert service.retry_degraded_redemption(deadline=12.0) is False
    after_fail = read_degraded_redemption(home)
    assert after_fail is not None
    assert after_fail["attempts"] == 2
    assert after_fail["retryable"] is True
    assert peer.timeouts[-1] == ("invite-redeem", 12.0)
    assert any(event == "membership.redemption.retry-failed" for _, _, event, _ in events)

    _force_due(home)
    assert service.retry_degraded_redemption() is True
    assert read_degraded_redemption(home) is None
    assert json.loads(receipt_path(home, "space-root").read_text())["state"] == "complete"
    completed = [fields for _, _, event, fields in events if event == "membership.redemption.completed"]
    assert completed and completed[0]["tailnetId"] == "space-root"
    assert completed[0]["attempts"] == 2


def test_retry_degraded_redemption_permanent_and_unexpected_errors(tmp_path: Path) -> None:
    authority = StoreOnlySidecarDouble(owner="alice", device_id="node-a")
    authority.seed("space-root")
    auth_service = TailnetService(
        home=tmp_path / "auth",
        rpc=authority.membership_request,
        keys=authority.key_port(),
    )
    invite = auth_service.invite(
        auth_service.bind(RootSpace(space_id="space-root")),
        InviteGrant(space_id="space-root", expires_at_ms=authority.now_ms + 600_000),
        Op(operation_id="issue-retry-2"),
    ).to_dict()["invite"]

    home = tmp_path / "bob"
    _seed_pending(home, invite)
    record_degraded_redemption(
        home,
        tailnet_id="space-root",
        invite_id=invite["inviteId"],
        code="AUTHORITY_UNREACHABLE",
        error="offline",
    )
    _force_due(home)

    broken_calls = 0

    def broken_rpc(_op: str, _params: dict[str, Any]) -> dict[str, Any]:
        nonlocal broken_calls
        broken_calls += 1
        raise RuntimeError("transport broke")

    events: list[tuple[str, str, str, dict[str, Any]]] = []
    broken_service = TailnetService(
        home=home,
        rpc=broken_rpc,
        logger=lambda level, domain, event, **fields: events.append(
            (level, domain, event, fields)
        ),
    )
    assert broken_service.retry_degraded_redemption() is False
    assert broken_calls == 1
    after_exc = read_degraded_redemption(home)
    assert after_exc is not None
    assert after_exc["code"] == "RuntimeError"
    assert after_exc["attempts"] == 2
    assert after_exc["retryable"] is True
    assert broken_service.retry_degraded_redemption() is False
    assert broken_calls == 1

    _force_due(home)
    peer = authority.for_peer(owner="bob", device_id="node-b")
    peer.failures["invite-redeem"] = "INVITE_EXPIRED"
    perm_service = TailnetService(home=home, rpc=peer.membership_request)
    assert perm_service.retry_degraded_redemption() is False
    stale = read_degraded_redemption(home)
    assert stale is not None
    assert stale["code"] == "INVITE_EXPIRED"
    assert stale["retryable"] is False
    assert stale["nextAttemptAtMs"] is None

    calls_after_stale = len(peer.calls)
    assert perm_service.retry_degraded_redemption() is False
    assert len(peer.calls) == calls_after_stale


def test_retry_degraded_redemption_cleans_up_completed_and_holds_other_stale(
    tmp_path: Path,
) -> None:
    authority = StoreOnlySidecarDouble(owner="alice", device_id="node-a")
    authority.seed("space-live")
    authority.seed("space-stale")
    auth_service = TailnetService(
        home=tmp_path / "auth",
        rpc=authority.membership_request,
        keys=authority.key_port(),
    )
    inv_live = auth_service.invite(
        auth_service.bind(RootSpace(space_id="space-live")),
        InviteGrant(space_id="space-live", expires_at_ms=authority.now_ms + 600_000),
        Op(operation_id="issue-live"),
    ).to_dict()["invite"]
    inv_stale = auth_service.invite(
        auth_service.bind(RootSpace(space_id="space-stale")),
        InviteGrant(space_id="space-stale", expires_at_ms=authority.now_ms + 600_000),
        Op(operation_id="issue-stale"),
    ).to_dict()["invite"]

    home = tmp_path / "bob"
    _seed_pending(home, inv_live)
    _seed_pending(home, inv_stale, last_error="INVITE_EXPIRED")
    record_degraded_redemption(
        home,
        tailnet_id="space-live",
        invite_id=inv_live["inviteId"],
        code="AUTHORITY_UNREACHABLE",
        error="offline",
    )
    _force_due(home)

    peer = authority.for_peer(owner="bob", device_id="node-b")
    service = TailnetService(home=home, rpc=peer.membership_request)
    assert service.retry_degraded_redemption() is True

    promoted = read_degraded_redemption(home)
    assert promoted is not None
    assert promoted["tailnetId"] == "space-stale"
    assert promoted["code"] == "INVITE_EXPIRED"
    assert promoted["retryable"] is False
