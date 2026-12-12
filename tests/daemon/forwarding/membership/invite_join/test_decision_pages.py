"""Check decision pages before any row is handed to organization reconciliation."""

import pytest

from mobe.core.edge.services.tailnet.lifecycle.service import _page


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
