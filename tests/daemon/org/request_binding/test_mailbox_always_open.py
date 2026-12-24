"""Tests for always-open org request mailboxes and non-member acceptRequests gating."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network.request import (
    deterministic_operation_id,
    process_org_mailbox_once,
    read_accept_requests,
    read_issuance_state,
    read_request_mailbox_ref,
    read_request_record,
    record_24h_approval,
    write_private_mailbox,
    write_request_record,
)
from mobe.core.domain.cells.kinds.org.network.request.invitations.polling import poll_targets
from mobe.core.domain.cells.kinds.org.network.request.issuer import issue_bound_credential
from mobe.core.domain.cells.kinds.org.network.request.policy import (
    commit_request_policy_set,
    org_address,
    org_mailbox_locator,
    prepare_request_policy_set,
)
from mobe.core.domain.cells.kinds.org.network.request.store import check_24h_quota
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.identity import ORG_META_DOC
from mobe.kernel import ipc_errors
from tests.daemon.org.cell_actor.member_admit.test_member_admit_callback import (
    BOB_UID,
    CAROL_UID,
    _close_app,
)
from tests.daemon.org.cell_actor.test_org_cell_actor import ALICE_OWNER, ALICE_UID
from tests.daemon.org.request_binding.test_worker_same_account import (
    MAILBOX_ID,
    NOW_MS,
    _prepare,
)


def _set_accept_requests(app: Any, directory: str, accept: bool) -> None:
    fs = app._orgfs_runtime.facade
    raw = fs.read_text(directory, ORG_META_DOC)
    meta = json.loads(raw[0] if isinstance(raw, tuple) else raw)
    meta["acceptRequests"] = accept
    fs.write_text(directory, ORG_META_DOC, json.dumps(meta, sort_keys=True))


@pytest.mark.parametrize("member_case", ["owner", "member"])
@pytest.mark.parametrize("scope", ["root", "child"])
def test_closed_switch_still_approves_existing_seat_and_skips_24h_quota(
    tmp_path: Path,
    member_case: str,
    scope: str,
) -> None:
    state = _prepare(tmp_path, org_stem="group-closed-seat", member_case=member_case, scope=scope)
    app = state["app"]
    try:
        _set_accept_requests(app, state["directory"], False)
        ports = replace(state["ports"], max_approvals_per_24h=0)
        targets = poll_targets(app.mobe_home, app._orgfs_runtime.facade, state["directory"], NOW_MS)
        assert len(targets) == 1 and targets[0].mailbox_id == MAILBOX_ID

        summary = process_org_mailbox_once(
            home=app.mobe_home,
            fs=app._orgfs_runtime.facade,
            org=state["org"],
            space_id=state["directory"],
            tailnet_id=state["tailnet_id"],
            ports=ports,
            now_ms=NOW_MS,
            account_generation=lambda: (ALICE_OWNER, ALICE_UID, app.user_issuer, 1),
        )
        assert summary == {"approved": 1, "rejected": 0, "deferred": 0, "skipped": 0}
        assert state["mailbox"].replies[-1]["decision"] == "approve"
        assert len(state["invite_calls"]) == 1
        assert state["invite_calls"][0]["existingMember"] is True
        allowed, _ = check_24h_quota(app.mobe_home, state["directory"], now_ms=NOW_MS, limit=1)
        assert allowed is True
    finally:
        _close_app(app)


def test_closed_switch_rejects_non_member_before_quota(tmp_path: Path) -> None:
    state = _prepare(tmp_path, org_stem="group-closed-new", member_case="new", scope="root")
    app = state["app"]
    try:
        _set_accept_requests(app, state["directory"], False)
        record_24h_approval(app.mobe_home, state["directory"], request_id="prior-req", now_ms=NOW_MS - 1000)
        ports = replace(state["ports"], max_approvals_per_24h=1)

        summary = process_org_mailbox_once(
            home=app.mobe_home,
            fs=app._orgfs_runtime.facade,
            org=state["org"],
            space_id=state["directory"],
            tailnet_id=state["tailnet_id"],
            ports=ports,
            now_ms=NOW_MS,
            account_generation=lambda: (ALICE_OWNER, ALICE_UID, app.user_issuer, 1),
        )
        assert summary == {"approved": 0, "rejected": 1, "deferred": 0, "skipped": 0}
        assert state["invite_calls"] == []
        assert state["sealed"] == []
        assert state["mailbox"].replies[-1]["decision"] == "refuse"
        assert state["mailbox"].replies[-1]["errorCode"] == "org_requests_closed"
    finally:
        _close_app(app)


def test_switch_closed_between_precheck_and_issue_refuses_non_member_in_lock(tmp_path: Path) -> None:
    state = _prepare(tmp_path, org_stem="group-race-close", member_case="new", scope="root")
    app = state["app"]
    try:
        inner_issuer = state["ports"].issuer

        class _ClosingBeforeIssue:
            def issue_and_encrypt(self, **kwargs: Any) -> Any:
                _set_accept_requests(app, state["directory"], False)
                return inner_issuer.issue_and_encrypt(**kwargs)

        ports = replace(state["ports"], issuer=_ClosingBeforeIssue())
        summary = process_org_mailbox_once(
            home=app.mobe_home,
            fs=app._orgfs_runtime.facade,
            org=state["org"],
            space_id=state["directory"],
            tailnet_id=state["tailnet_id"],
            ports=ports,
            now_ms=NOW_MS,
            account_generation=lambda: (ALICE_OWNER, ALICE_UID, app.user_issuer, 1),
        )
        assert summary == {"approved": 0, "rejected": 1, "deferred": 0, "skipped": 0}
        assert state["invite_calls"] == []
        assert state["mailbox"].replies[-1]["decision"] == "refuse"
        assert state["mailbox"].replies[-1]["errorCode"] == "org_requests_closed"
    finally:
        _close_app(app)


def test_seat_revoked_before_issue_refuses_with_member_revoked(tmp_path: Path) -> None:
    state = _prepare(tmp_path, org_stem="group-race-revoke", member_case="member", scope="root")
    app = state["app"]
    try:
        calls = {"n": 0}
        real_seat = state["ports"].seat_version
        assert real_seat is not None

        def revoking_seat(**kwargs: Any) -> tuple[str, dict[str, Any] | None]:
            calls["n"] += 1
            if calls["n"] == 1:
                return real_seat(**kwargs)
            return "", None

        service = app.org_request_admission.authority_service()
        with pytest.raises(OrgNetworkError) as err:
            issue_bound_credential(
                service,
                sidecar_mailbox=app._sidecar_mailbox,
                operation_id="op-revoked-seat",
                org=state["org"],
                space_id=state["directory"],
                tailnet_id=state["tailnet_id"],
                mailbox_id=MAILBOX_ID,
                verified_sub=BOB_UID,
                preferred_username="bob",
                device_public_key=state["peer"],
                request_id="req-revoked-seat",
                existing_member=True,
                seat_version=lambda **_: ("", None),
            )
        assert err.value.code == "MEMBER_REVOKED"
        assert state["invite_calls"] == []

        app.org_request_admission.authority_ports.issuer._seat_version = revoking_seat
        ports = replace(state["ports"], seat_version=revoking_seat)
        summary = process_org_mailbox_once(
            home=app.mobe_home,
            fs=app._orgfs_runtime.facade,
            org=state["org"],
            space_id=state["directory"],
            tailnet_id=state["tailnet_id"],
            ports=ports,
            now_ms=NOW_MS,
            account_generation=lambda: (ALICE_OWNER, ALICE_UID, app.user_issuer, 1),
        )
        assert summary == {"approved": 0, "rejected": 1, "deferred": 0, "skipped": 0}
        assert state["mailbox"].replies[-1]["decision"] == "refuse"
        assert state["mailbox"].replies[-1]["errorCode"] == "member_revoked"
    finally:
        _close_app(app)


def test_unsent_issued_non_member_is_refused_if_switch_closed(tmp_path: Path) -> None:
    state = _prepare(tmp_path, org_stem="group-unsent-new", member_case="new", scope="root")
    app = state["app"]
    try:
        item = state["mailbox"].item
        op_id = deterministic_operation_id(state["directory"], MAILBOX_ID, item.request_id)
        write_request_record(
            app.mobe_home,
            {
                "spaceId": state["directory"],
                "mailboxId": MAILBOX_ID,
                "requestId": item.request_id,
                "replyBindingVersion": 2,
                "operationId": op_id,
                "sub": CAROL_UID,
                "preferredUsername": "carol",
                "devicePublicKey": state["peer"],
                "state": "issued",
                "decision": "approve",
                "replyCiphertext": "sealed-ciphertext-placeholder",
                "grantExpiresAtMs": NOW_MS + 60_000,
                "errorCode": None,
                "retryAfterMs": None,
                "createdAtMs": NOW_MS - 500,
                "updatedAtMs": NOW_MS - 500,
            },
        )
        _set_accept_requests(app, state["directory"], False)
        summary = process_org_mailbox_once(
            home=app.mobe_home,
            fs=app._orgfs_runtime.facade,
            org=state["org"],
            space_id=state["directory"],
            tailnet_id=state["tailnet_id"],
            ports=state["ports"],
            now_ms=NOW_MS,
            account_generation=lambda: (ALICE_OWNER, ALICE_UID, app.user_issuer, 1),
        )
        assert summary == {"approved": 0, "rejected": 1, "deferred": 0, "skipped": 0}
        assert state["mailbox"].replies[-1]["decision"] == "refuse"
        assert state["mailbox"].replies[-1]["errorCode"] == "org_requests_closed"
        rec = read_request_record(app.mobe_home, state["directory"], MAILBOX_ID, item.request_id)
        assert rec is not None and rec["decision"] == "refuse"
    finally:
        _close_app(app)


def test_policy_none_preserves_closed_switch_and_locator_is_ungated(tmp_path: Path) -> None:
    state = _prepare(tmp_path, org_stem="group-policy-none", member_case="owner", scope="root")
    app = state["app"]
    try:
        service = app.org_request_admission.authority_service()
        _set_accept_requests(app, state["directory"], False)
        plan = prepare_request_policy_set(service, state["org"], None)
        assert plan.accept is None
        commit_request_policy_set(
            service, state["org"], None, issuer=app.user_issuer, mailbox_id="mbx-kept-closed",
        )
        assert read_accept_requests(app._orgfs_runtime.facade, state["directory"]) is False
        assert read_request_mailbox_ref(app._orgfs_runtime.facade, state["directory"]) == (
            app.user_issuer,
            "mbx-kept-closed",
        )
        with pytest.raises(OrgNetworkError) as closed_err:
            org_address(service, state["org"])
        assert closed_err.value.code == ipc_errors.ORG_REQUESTS_CLOSED
        locator = org_mailbox_locator(service, state["org"])
        assert locator is not None and locator["mailboxId"] == "mbx-kept-closed"

        issuance_missing = read_issuance_state(app.mobe_home, state["directory"], "no-such-op")
        assert issuance_missing is None
        write_private_mailbox(
            app.mobe_home,
            org=state["org"],
            space_id=state["directory"],
            issuer=app.user_issuer,
            mailbox_id="mbx-kept-closed",
            state="active",
            now_ms=NOW_MS,
        )
        assert app.org_request_admission.locator(state["org"]) == locator["address"]
    finally:
        _close_app(app)
