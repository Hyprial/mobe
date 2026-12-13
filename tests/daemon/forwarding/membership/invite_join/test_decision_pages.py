"""Check decision pages before any row is handed to organization reconciliation."""

import hashlib
from unittest.mock import Mock, call

import pytest

from mobe.core.edge.services.forwarding import ForwardingSidecarError
from mobe.core.edge.services.tailnet.lifecycle.service import TailnetService, _page
from mobe.core.runtime.ports import Op


def issued(invite_id):
    return {
        "tailnetId": "root",
        "spaceId": "child",
        "inviteId": invite_id,
        "generation": "issue-1",
        "state": "issued",
        "owner": "",
        "peer": "",
        "deviceId": "",
        "masterPublic": "",
        "serverPublic": "",
    }


def redeemed(invite_id):
    return dict(
        issued(invite_id),
        state="redeemed",
        owner="bob",
        deviceId="bob-dev",
        peer="peer",
        masterPublic="master",
        serverPublic="server",
        boundSubject="uid-1",
    )


def test_page_accepts_both_withdrawal_histories_and_preserves_scope():
    rows = [
        issued("b"),
        dict(issued("bb"), state="expired", boundSubject="uid-1"),
        redeemed("c"),
        dict(issued("d"), state="withdrawn"),
        dict(redeemed("e"), state="withdrawn"),
    ]
    assert _page({"decisions": rows, "next": "e"}, "root", "a") == (rows, "e")
    assert _page({"decisions": [], "next": ""}, "root", "e") == ([], "")


def test_page_size_limit_includes_the_last_allowed_record():
    rows = [issued(f"id-{i:02d}") for i in range(65)]
    assert _page({"decisions": rows[:64], "next": "id-63"}, "root", "") == (
        rows[:64],
        "id-63",
    )
    with pytest.raises(ValueError):
        _page({"decisions": rows, "next": ""}, "root", "")


@pytest.mark.parametrize(
    "page",
    [
        {"decisions": [], "next": "a"},
        {"decisions": [issued("a")], "next": ""},
        {"decisions": [issued("b"), issued("b")], "next": ""},
        {"decisions": [issued("c"), issued("b")], "next": ""},
        {"decisions": [issued("b")], "next": "c"},
        {"decisions": [], "next": "", "extra": True},
        {"decisions": []},
        {"decisions": {}, "next": ""},
    ],
)
def test_page_requires_strict_progress_from_the_requested_cursor(page):
    with pytest.raises(ValueError):
        _page(page, "root", "a")


@pytest.mark.parametrize(
    "row",
    [
        dict(issued("b"), tailnetId="other"),
        dict(issued("b"), spaceId=""),
        dict(issued("b"), generation=""),
        dict(issued("b"), generation=1),
        dict(issued("b"), state="claimed"),
        dict(issued("b"), state="redeemed"),
        dict(redeemed("b"), state="issued"),
        dict(redeemed("b"), state="expired"),
        dict(redeemed("b"), peer=""),
        dict(redeemed("b"), boundSubject="user:uid-1"),
        dict(redeemed("b"), boundSubject=""),
        dict(redeemed("b"), extra="unknown"),
        {"inviteId": "b"},
    ],
)
def test_invalid_second_row_rejects_the_entire_page(row):
    with pytest.raises(ValueError):
        _page({"decisions": [issued("a"), row], "next": ""}, "root", "")


def _service(tmp_path):
    service, request = TailnetService(home=tmp_path), Mock()
    service._rpc.request = request
    return service, request


def withdrawal_receipt(consumed=False):
    base = {
        k: v
        for k, v in (redeemed("b") if consumed else issued("b")).items()
        if k != "boundSubject"
    }
    return dict(base, state="withdrawn", withdrawn=True, consumed=consumed)


def test_invitation_decisions_forwards_cursor_with_bounded_deadline(tmp_path):
    service, request = _service(tmp_path)
    first, second = [issued("b")], [redeemed("c")]
    request.side_effect = [
        {"decisions": first, "next": "b"},
        {"decisions": second, "next": ""},
    ]
    assert service.invitation_decisions("root") == (first, "b")
    assert service.invitation_decisions("root", "b") == (second, "")
    assert request.call_args_list == [
        call("invite-decisions", {"tailnetId": "root"}, deadline=1.0),
        call("invite-decisions", {"tailnetId": "root", "after": "b"}, deadline=1.0),
    ]


@pytest.mark.parametrize(
    "raw",
    [
        {"decisions": [issued("b"), dict(redeemed("c"), peer="")], "next": ""},
        {"decisions": [issued("a")], "next": ""},
        {"decisions": [issued("b")], "next": "c"},
        None,
        ["not-a-dict"],
    ],
)
def test_invitation_decisions_refuses_invalid_pages_with_invalid_status(tmp_path, raw):
    service, request = _service(tmp_path)
    request.return_value = raw
    with pytest.raises(ForwardingSidecarError) as exc:
        service.invitation_decisions("root", "a")
    assert exc.value.code == "INVALID_STATUS"
    request.assert_called_once_with(
        "invite-decisions", {"tailnetId": "root", "after": "a"}, deadline=1.0
    )


def test_withdraw_invitation_uses_stable_operation_and_bounded_deadline(tmp_path):
    service, request = _service(tmp_path)
    request.side_effect = [
        withdrawal_receipt(False),
        withdrawal_receipt(True),
        dict(withdrawal_receipt(False), generation="issue-2"),
    ]
    assert service.withdraw_invitation("root", "b", "issue-1") is None
    assert service.withdraw_invitation("root", "b", "issue-1") is None
    assert service.withdraw_invitation("root", "b", "issue-2") is None
    op1 = "withdraw-invite-" + hashlib.sha256(b"root\0b\0issue-1").hexdigest()
    op2 = "withdraw-invite-" + hashlib.sha256(b"root\0b\0issue-2").hexdigest()
    p1 = {
        "operationId": op1,
        "tailnetId": "root",
        "inviteId": "b",
        "generation": "issue-1",
    }
    p2 = {
        "operationId": op2,
        "tailnetId": "root",
        "inviteId": "b",
        "generation": "issue-2",
    }
    assert op1 != op2
    assert request.call_args_list == [
        call("invite-withdraw", p1, deadline=1.0),
        call("invite-withdraw", p1, deadline=1.0),
        call("invite-withdraw", p2, deadline=1.0),
    ]


@pytest.mark.parametrize(
    "receipt",
    [
        dict(withdrawal_receipt(), extra="unknown"),
        dict(withdrawal_receipt(), withdrawn=False),
        dict(withdrawal_receipt(), state="redeemed"),
        dict(withdrawal_receipt(), tailnetId="other"),
        dict(withdrawal_receipt(), inviteId="other"),
        dict(withdrawal_receipt(), generation="issue-2"),
        {k: v for k, v in withdrawal_receipt().items() if k != "consumed"},
        dict(withdrawal_receipt(True), consumed=False),
        dict(withdrawal_receipt(), consumed=True),
        dict(withdrawal_receipt(True), peer=""),
        dict(withdrawal_receipt(), spaceId=""),
        dict(withdrawal_receipt(), consumed=1),
        dict(withdrawal_receipt(), consumed="true"),
        None,
        ["withdrawn"],
    ],
)
def test_withdraw_invitation_refuses_mismatched_receipt_with_invalid_status(
    tmp_path, receipt
):
    service, request = _service(tmp_path)
    request.return_value = receipt
    with pytest.raises(ForwardingSidecarError) as exc:
        service.withdraw_invitation("root", "b", "issue-1")
    assert exc.value.code == "INVALID_STATUS"


def test_revoke_withdrawn_device_sends_revision_guarded_member_revoke(tmp_path):
    service, request = _service(tmp_path)
    assert (
        service.revoke_withdrawn_device("root", "bob-dev", 7, Op("revoke-op-1", 2.5))
        is None
    )
    request.assert_called_once_with(
        "member-revoke",
        {
            "operationId": "revoke-op-1",
            "tailnetId": "root",
            "deviceIds": ["bob-dev"],
            "expectedRevision": 7,
            "confirmed": True,
            "reason": "invite-withdrawn",
        },
        deadline=2.5,
    )
