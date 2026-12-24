"""Tests for always-open org request mailboxes and non-member acceptRequests gating."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.daemon_wiring.onboarding.org_mailbox import OrgRequestAdmission
from mobe.core.domain.cells.kinds.org.network.authorities.login import WaitingAuthority
from mobe.core.domain.cells.kinds.org.network.request import (
    deterministic_operation_id,
    process_org_mailbox_once,
    read_accept_requests,
    read_private_mailbox,
    write_issuance_state,
    read_issuance_state,
    read_request_mailbox_ref,
    read_request_record,
    record_24h_approval,
    write_private_mailbox,
    write_request_record,
)
from mobe.core.domain.cells.kinds.org.network.request.invitations.polling import poll_targets
from mobe.core.domain.cells.kinds.org.network.request.address import OrgAddressV2
from mobe.core.domain.cells.kinds.org.network.request.invitations.upkeep import (
    _backfill_candidates,
    mailbox_backfill,
)
from mobe.core.domain.cells.kinds.org.network.request.issuer import issue_bound_credential
from mobe.core.domain.cells.kinds.org.network.request.operations import ipc_org_address, ipc_org_mailbox_locator
from mobe.core.domain.cells.kinds.org.network.request.policy import (
    commit_request_policy_set,
    execute_mailbox_create,
    org_address,
    org_mailbox_locator,
    prepare_request_policy_set,
)
from mobe.core.domain.cells.kinds.org.network.request.store import check_24h_quota
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.domain.cells.kinds.user.interface import MailboxClosedError
from mobe.identity import ORG_META_DOC
from mobe.kernel import DaemonRequestError, ipc_errors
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


class _FixedRandom:
    def uniform(self, low: float, _high: float) -> float:
        return low


def _backfill_app(tmp_path: Path, orgs: dict[str, dict[str, Any]]) -> tuple[Any, list[str], list[tuple[str, str]]]:
    opened: list[str] = []
    logs: list[tuple[str, str]] = []
    spaces = [
        SimpleNamespace(space_id=sid, name=org, owner=f"user:{ALICE_OWNER}")
        for sid, info in orgs.items()
        for org in [info["org"]]
    ]

    class _FakeFs:
        def spaces(self) -> list[Any]:
            return list(spaces)

        def space_meta(self, _space_id: str) -> dict[str, Any]:
            return {}

        def read_text(self, space_id: str, doc: str) -> tuple[str, None]:
            if doc == ORG_META_DOC and space_id in orgs:
                return json.dumps(orgs[space_id]["meta"]), None
            raise ValueError("missing")

    class _Admission:
        def __init__(self) -> None:
            self.outcomes: dict[str, Any] = {}

        def open_mailbox(self, org: str) -> dict[str, Any]:
            opened.append(org)
            outcome = self.outcomes.get(org)
            if isinstance(outcome, Exception):
                raise outcome
            for sid, info in orgs.items():
                if info["org"] == org:
                    info["meta"]["requestMailbox"] = {"issuer": "https://login.example.com", "mailboxId": f"mbx-{org}"}
                    write_private_mailbox(
                        tmp_path,
                        org=org,
                        space_id=sid,
                        issuer="https://login.example.com",
                        mailbox_id=f"mbx-{org}",
                        state="active",
                        now_ms=NOW_MS,
                    )
            return {"org": org, "accept": False}

    admission = _Admission()
    app = SimpleNamespace(
        mobe_home=tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        network_isolated=False,
        _orgfs_runtime=SimpleNamespace(facade=_FakeFs()),
        org_request_admission=admission,
        _log=lambda level, _comp, event, **_kw: logs.append((level, event)),
    )
    return app, opened, logs


def test_backfill_spreads_opens_and_respects_rate_limit_and_restart(tmp_path: Path) -> None:
    s1 = "11111111-1111-4111-8111-111111111111"
    s2 = "22222222-2222-4222-8222-222222222222"
    s3 = "33333333-3333-4333-8333-333333333333"
    orgs = {
        s1: {"org": f"group-{s1}", "meta": {"state": "active", "acceptRequests": False}},
        s2: {"org": f"group-{s2}", "meta": {"state": "active", "acceptRequests": False}},
        s3: {
            "org": f"group-{s3}",
            "meta": {
                "state": "active",
                "acceptRequests": False,
                "requestMailbox": {"issuer": "https://login.example.com", "mailboxId": "mbx-existing"},
            },
        },
    }
    write_private_mailbox(
        tmp_path,
        org=f"group-{s3}",
        space_id=s3,
        issuer="https://login.example.com",
        mailbox_id="mbx-existing",
        state="active",
        now_ms=NOW_MS,
    )
    app, opened, _ = _backfill_app(tmp_path, orgs)
    now = [0.0]
    step = mailbox_backfill(
        app,
        clock=lambda: now[0],
        rng=_FixedRandom(),
        is_live_authority=lambda _tid: True,
    )

    assert step() == 60.0
    assert opened == []

    now[0] = 60.0
    assert step() == 3600.0
    assert opened == [f"group-{s1}"]

    now[0] = 100.0
    assert step() == 3560.0
    assert opened == [f"group-{s1}"]

    app.org_request_admission.outcomes[f"group-{s2}"] = DaemonRequestError(
        ipc_errors.RATE_LIMITED, "slow down", {"retryAfterMs": 120_000},
    )
    now[0] = 3660.0
    delay = step()
    assert delay == 125.0
    assert opened == [f"group-{s1}", f"group-{s2}"]

    app.org_request_admission.outcomes.pop(f"group-{s2}")
    now[0] = 3785.0
    assert step() == 3600.0
    assert opened == [f"group-{s1}", f"group-{s2}", f"group-{s2}"]

    restarted = mailbox_backfill(
        app,
        clock=lambda: now[0],
        rng=_FixedRandom(),
        is_live_authority=lambda _tid: True,
    )
    now[0] = 10_000.0
    restarted()
    assert opened == [f"group-{s1}", f"group-{s2}", f"group-{s2}"]


def test_backfill_stops_quietly_on_mailbox_limit_and_preserves_active_invitation(tmp_path: Path) -> None:
    from mobe.core.domain.cells.kinds.org.network.request.invitations.ledger import (
        InvitationBox,
        invitation_box,
    )
    from mobe.core.domain.cells.kinds.org.network.request.invitations.upkeep import releasing

    s1 = "44444444-4444-4444-8444-444444444444"
    s2 = "55555555-5555-4555-8555-555555555555"
    orgs = {
        s1: {"org": f"group-{s1}", "meta": {"state": "active", "acceptRequests": False}},
        s2: {"org": f"group-{s2}", "meta": {"state": "active", "acceptRequests": False}},
    }
    active_invite = InvitationBox(
        address=OrgAddressV2(s1, "https://login.example.com", "mbx-inv-active", "nodekey:" + "11" * 32),
        tailnet_id=s1,
        grants={"a" * 64: [NOW_MS + 3_600_000, "b" * 64]},
    )
    active_invite.save(tmp_path)

    app, opened, logs = _backfill_app(tmp_path, orgs)
    app.org_request_admission.outcomes[f"group-{s1}"] = DaemonRequestError(
        ipc_errors.ORG_MAILBOX_LIMIT_REACHED, "account limit reached",
    )
    now = [0.0]
    step = mailbox_backfill(
        app,
        clock=lambda: now[0],
        rng=_FixedRandom(),
        is_live_authority=lambda _tid: True,
    )

    now[0] = 60.0
    delay = step()
    assert delay == 3600.0
    assert opened == [f"group-{s1}"]
    assert not any(level in {"warn", "error"} for level, _ in logs)

    now[0] = 600.0
    step()
    assert opened == [f"group-{s1}"]

    now[0] = 4000.0
    step()
    assert opened == [f"group-{s1}", f"group-{s2}"]

    kept_invite = invitation_box(tmp_path, s1)
    assert kept_invite is not None and kept_invite.address.mailbox_id == "mbx-inv-active"
    assert not releasing(tmp_path, "mbx-inv-active")


class _ReplacingMailbox:
    def __init__(self, inner: Any, issuer: str) -> None:
        self.inner = inner
        self.issuer = issuer
        self.saved = MAILBOX_ID
        self.closed = {MAILBOX_ID}
        self.created: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def create_mailbox(self, _org_id: str, **_: Any) -> Any:
        self.saved = f"mbx-replacement-{len(self.created) + 1}"
        self.created.append(self.saved)
        return SimpleNamespace(mailbox_id=self.saved, issuer=self.issuer)

    def lookup_mailbox_for_org(self, _org_id: str) -> Any:
        return SimpleNamespace(mailbox_id=self.saved, issuer=self.issuer)

    def local_mailboxes(self) -> tuple[Any, ...]:
        return ()

    def forget_mailbox_capability(self, _mailbox_id: str) -> None:
        return None

    def list_requests(self, mailbox_id: str, **options: Any) -> Any:
        if mailbox_id in self.closed:
            raise MailboxClosedError(remote_error="mailbox_closed")
        return self.inner.list_requests(mailbox_id, **options)


def _replacing_state(tmp_path: Path) -> tuple[dict[str, Any], _ReplacingMailbox, Any]:
    state = _prepare(tmp_path, org_stem="group-unfinished", member_case="owner", scope="root")
    app = state["app"]
    mailbox = _ReplacingMailbox(state["mailbox"], app.user_issuer)
    admission = OrgRequestAdmission(app, lambda *_: mailbox, None)
    app.org_request_admission = admission
    app._request_mailbox_ports = admission.authority_ports
    return state, mailbox, admission.authority_service()


def _candidates(app: Any) -> list[str]:
    return [space_id for space_id, _ in _backfill_candidates(app, set(), lambda _tailnet: True)]


def _published(state: dict[str, Any]) -> str:
    ref = read_request_mailbox_ref(state["app"]._orgfs_runtime.facade, state["directory"])
    assert ref is not None
    return ref[1]


def _backfill_once(app: Any) -> None:
    now = [0.0]
    step = mailbox_backfill(app, clock=lambda: now[0], rng=_FixedRandom(), is_live_authority=lambda _tid: True)
    now[0] = 60.0
    step()


def _interrupt_replacement(state: dict[str, Any], service: Any) -> None:
    plan = prepare_request_policy_set(service, state["org"], None)
    execute_mailbox_create(service, plan)


def test_backfill_commits_a_replacement_saved_before_an_interruption(tmp_path: Path) -> None:
    state, mailbox, service = _replacing_state(tmp_path)
    app = state["app"]
    try:
        _interrupt_replacement(state, service)
        assert _published(state) == MAILBOX_ID
        assert read_private_mailbox(app.mobe_home, state["directory"])["replaces"] == MAILBOX_ID
        assert state["directory"] in _candidates(app)

        _backfill_once(app)

        assert _published(state) == "mbx-replacement-1"
        assert mailbox.created == ["mbx-replacement-1"]
        assert state["directory"] not in _candidates(app)
    finally:
        _close_app(app)


def test_backfill_leaves_a_mailbox_published_by_another_device(tmp_path: Path) -> None:
    state, _mailbox, service = _replacing_state(tmp_path)
    app = state["app"]
    try:
        _interrupt_replacement(state, service)
        commit_request_policy_set(
            service, state["org"], None, issuer=app.user_issuer, mailbox_id="mbx-other-device",
        )

        assert state["directory"] not in _candidates(app)
    finally:
        _close_app(app)


def test_backfill_recovers_a_failed_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state, mailbox, service = _replacing_state(tmp_path)
    app = state["app"]
    try:
        store = type(service._store)

        def refuse(*_args: Any, **_kwargs: Any) -> None:
            raise OSError("write refused")

        with monkeypatch.context() as patched:
            patched.setattr(store, "put_org_meta", refuse)
            with pytest.raises(DaemonRequestError):
                app.org_request_admission.open_mailbox(state["org"])
        assert _published(state) == MAILBOX_ID

        _backfill_once(app)

        assert _published(state) == "mbx-replacement-1"
        assert mailbox.created == ["mbx-replacement-1"]
    finally:
        _close_app(app)


def test_capped_organization_is_retried_after_six_hours(tmp_path: Path) -> None:
    space_id = "66666666-6666-4666-8666-666666666666"
    org = f"group-{space_id}"
    app, opened, _ = _backfill_app(
        tmp_path, {space_id: {"org": org, "meta": {"state": "active", "acceptRequests": False}}},
    )
    app.org_request_admission.outcomes[org] = DaemonRequestError(
        ipc_errors.ORG_MAILBOX_LIMIT_REACHED, "account limit reached",
    )
    now = [0.0]
    step = mailbox_backfill(app, clock=lambda: now[0], rng=_FixedRandom(), is_live_authority=lambda _tid: True)
    now[0] = 60.0
    step()
    now[0] = 60.0 + 6 * 3600.0 - 1.0
    step()
    assert opened == [org]

    app.org_request_admission.outcomes.clear()
    now[0] = 60.0 + 7 * 3600.0
    step()

    assert opened == [org, org]


def _process(state: dict[str, Any], ports: Any) -> dict[str, int]:
    app = state["app"]
    return process_org_mailbox_once(
        home=app.mobe_home,
        fs=app._orgfs_runtime.facade,
        org=state["org"],
        space_id=state["directory"],
        tailnet_id=state["tailnet_id"],
        ports=ports,
        now_ms=NOW_MS,
        account_generation=lambda: (ALICE_OWNER, ALICE_UID, app.user_issuer, 1),
    )


def test_switch_closed_after_issue_refuses_a_non_member_before_the_first_send(tmp_path: Path) -> None:
    state = _prepare(tmp_path, org_stem="group-close-after-issue", member_case="new", scope="root")
    app = state["app"]
    try:
        inner_issuer = state["ports"].issuer

        class _ClosingAfterIssue:
            def issue_and_encrypt(self, **kwargs: Any) -> Any:
                issued = inner_issuer.issue_and_encrypt(**kwargs)
                _set_accept_requests(app, state["directory"], False)
                return issued

        summary = _process(state, replace(state["ports"], issuer=_ClosingAfterIssue()))

        assert summary == {"approved": 0, "rejected": 1, "deferred": 0, "skipped": 0}
        assert len(state["mailbox"].replies) == 1
        assert state["mailbox"].replies[-1]["errorCode"] == "org_requests_closed"
    finally:
        _close_app(app)


def _unreachable_seat(**_: Any) -> Any:
    raise RuntimeError("seat store unreadable")


_SEAT_CHANGES = {
    "removed": (lambda real, kwargs: ("", None), "member_revoked"),
    "conflict": (lambda real, kwargs: ("MEMBER_CONFLICT", None), "member_conflict"),
    "replaced": (lambda real, kwargs: ("", {**real(**kwargs)[1], "dirAddedAt": "later"}), "operation_conflict"),
    "unreachable": (lambda real, kwargs: ("AUTHORITY_UNREACHABLE", None), None),
    "error": (lambda real, kwargs: _unreachable_seat(), None),
}


@pytest.mark.parametrize("send", ["first", "again"])
@pytest.mark.parametrize("change", sorted(_SEAT_CHANGES))
def test_member_credential_is_not_sent_after_the_seat_changes(tmp_path: Path, send: str, change: str) -> None:
    state = _prepare(tmp_path, org_stem="group-seat-recheck", member_case="member", scope="root")
    app = state["app"]
    try:
        answer, code = _SEAT_CHANGES[change]
        real = state["ports"].seat_version
        calls = {"n": 0}
        unchanged = 1 if send == "first" else 2

        def seat_version(**kwargs: Any) -> Any:
            calls["n"] += 1
            return real(**kwargs) if calls["n"] <= unchanged else answer(real, kwargs)

        ports = replace(state["ports"], seat_version=seat_version)
        if send == "again":
            mailbox = state["mailbox"]
            reply = mailbox.reply_request

            def lost(*_args: Any, **_kwargs: Any) -> Any:
                raise OSError("reply lost")

            mailbox.reply_request = lost
            assert _process(state, ports)["deferred"] == 1
            mailbox.reply_request = reply

        summary = _process(state, ports)

        if code is None:
            assert summary["deferred"] == 1
            assert state["mailbox"].replies == []
        else:
            assert summary["rejected"] == 1
            assert [(row["decision"], row["errorCode"]) for row in state["mailbox"].replies] == [("refuse", code)]
    finally:
        _close_app(app)


def test_withdrawn_seat_credential_is_not_sent_again(tmp_path: Path) -> None:
    state = _prepare(tmp_path, org_stem="group-seat-withdrawn", member_case="member", scope="root")
    app = state["app"]
    try:
        mailbox = state["mailbox"]
        reply = mailbox.reply_request

        def lost(*_args: Any, **_kwargs: Any) -> Any:
            raise OSError("reply lost")

        mailbox.reply_request = lost
        assert _process(state, state["ports"])["deferred"] == 1
        mailbox.reply_request = reply
        operation = deterministic_operation_id(state["directory"], MAILBOX_ID, mailbox.item.request_id)
        issuance = read_issuance_state(app.mobe_home, state["directory"], operation)
        write_issuance_state(app.mobe_home, {**issuance, "seatWithdrawal": {"reason": "removed"}})

        assert _process(state, state["ports"])["rejected"] == 1
        assert mailbox.replies[-1]["errorCode"] == "operation_conflict"
    finally:
        _close_app(app)


def test_waiting_authority_address_follows_the_switch(tmp_path: Path) -> None:
    state = _prepare(tmp_path, org_stem="group-waiting-address", member_case="owner", scope="root")
    app = state["app"]
    try:
        def waiting_for(space_id: str, org: str) -> None:
            address = OrgAddressV2(space_id, app.user_issuer, MAILBOX_ID, "nodekey:" + "11" * 32)
            app._org_waiting_authorities = {space_id: WaitingAuthority(org, address, object())}

        waiting_for(state["directory"], state["org"])
        assert ipc_org_address(app, {"org": state["org"]})["mailboxId"] == MAILBOX_ID

        _set_accept_requests(app, state["directory"], False)
        with pytest.raises(DaemonRequestError) as closed:
            ipc_org_address(app, {"org": state["org"]})
        assert closed.value.code == ipc_errors.ORG_REQUESTS_CLOSED
        assert ipc_org_mailbox_locator(app, state["org"])["mailboxId"] == MAILBOX_ID

        unsynced = "77777777-7777-4777-8777-777777777777"
        waiting_for(unsynced, f"group-{unsynced}")
        with pytest.raises(DaemonRequestError) as syncing:
            ipc_org_address(app, {"org": f"group-{unsynced}"})
        assert syncing.value.code == "AUTHORITY_UNREACHABLE"
    finally:
        app._org_waiting_authorities = {}
        _close_app(app)


def test_a_finished_replacement_is_not_committed_again_when_the_old_mailbox_returns(tmp_path: Path) -> None:
    state, _mailbox, service = _replacing_state(tmp_path)
    app = state["app"]
    try:
        app.org_request_admission.open_mailbox(state["org"])
        assert _published(state) == "mbx-replacement-1"
        assert "replaces" not in read_private_mailbox(app.mobe_home, state["directory"])

        commit_request_policy_set(service, state["org"], None, issuer=app.user_issuer, mailbox_id=MAILBOX_ID)

        assert state["directory"] not in _candidates(app)
    finally:
        _close_app(app)


def test_backfill_forgets_the_replaced_mailbox_of_a_commit_that_was_interrupted_late(tmp_path: Path) -> None:
    state, _mailbox, service = _replacing_state(tmp_path)
    app = state["app"]
    try:
        _interrupt_replacement(state, service)
        commit_request_policy_set(
            service, state["org"], None, issuer=app.user_issuer, mailbox_id="mbx-replacement-1",
        )

        assert state["directory"] not in _candidates(app)
        assert "replaces" not in read_private_mailbox(app.mobe_home, state["directory"])
    finally:
        _close_app(app)
