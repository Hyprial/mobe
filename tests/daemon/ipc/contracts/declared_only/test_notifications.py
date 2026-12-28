"""The bell reads real events from the operator's own home."""

from contextlib import closing
import sqlite3

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.netendpoints import org_admission
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.org.cell_actor.member_admit.test_member_admit_callback import (
    BOB_UID,
    PEER_1,
    _close_app,
    _create_bound_org,
    _make_app,
    admit_org_member,
)


class Reader(DaemonApplication):
    def __init__(self, app):
        self.owner = app.owner
        self.user_id = app.user_id
        self.user_issuer = app.user_issuer
        self.mobe_home = app.mobe_home
        self.state_dir = app.state_dir

    def request(self, action, **params):
        return METHOD_REGISTRY.invoke(self, "notifications." + action, params)


@pytest.fixture
def authority(tmp_path):
    app = _make_app(tmp_path, node_id="bell")
    try:
        yield app
    finally:
        _close_app(app)


def join(app, org):
    space, _ = _create_bound_org(app, org)
    fields = dict(tailnet_id=space, space_id=space, invite_id="join-" + org,
                  owner=BOB_UID, device_id="dev-1", peer=PEER_1)
    assert admit_org_member(app, **fields) == ""
    assert admit_org_member(app, **fields) == ""


def test_empty_inbox_is_a_success_and_seen_cannot_hide_future_events(authority):
    reader = Reader(authority)
    assert reader.request("list") == {"items": [], "nextCursor": None}
    assert reader.request("status") == {"unseenCount": 0}
    assert reader.request("seen", throughSeq=99) == {"unseenCount": 0}
    join(authority, "group-start")
    assert reader.request("status") == {"unseenCount": 1}


def test_completed_membership_is_deduplicated_paged_and_seen_across_restart(authority):
    reader = Reader(authority)
    join(authority, "group-first")
    join(authority, "group-second")
    page = reader.request("list", limit=1)
    newest, = page["items"]
    assert newest["target"] == {"kind": "org", "org": "group-second", "tab": "members"}
    assert newest["kind"] == "org-member-joined"
    assert newest["unseen"] and newest["text"] and newest["atMs"] > 0
    assert reader.request("status") == {"unseenCount": 2}
    join(authority, "group-third")
    rest = reader.request("list", cursor=page["nextCursor"])
    older, = rest["items"]
    assert rest["nextCursor"] is None
    assert older["target"]["org"] == "group-first"
    assert older["seq"] < newest["seq"]
    assert reader.request("seen", throughSeq=newest["seq"]) == {"unseenCount": 1}
    assert Reader(authority).request("seen", throughSeq=older["seq"]) == {"unseenCount": 1}
    assert [item["unseen"] for item in reader.request("list")["items"]] == [True, False, False]


def test_join_shows_the_admitted_member_and_org_name_but_targets_the_stable_key(authority, monkeypatch):
    observed = []
    record = org_admission.member_joined

    def observe(app, **event):
        observed.append(event)
        record(app, **event)

    monkeypatch.setattr(org_admission, "member_joined", observe)
    space, _ = _create_bound_org(authority, "group-directory")
    fs = authority._orgfs_runtime.facade
    fs.update_space_meta(space, {"orgName": "校样团队"})
    fields = dict(tailnet_id=space, space_id=space, invite_id="join-person",
                  owner="copyeditor", device_id="dev-1", peer=PEER_1)
    assert admit_org_member(authority, **fields) == ""
    event, = observed
    assert set(event) == {"org", "org_name", "member", "added_at"}
    assert event["org_name"] == "校样团队"
    fs.update_space_meta(space, {"orgName": "新名称"})
    assert admit_org_member(authority, **fields) == ""
    item, = Reader(authority).request("list")["items"]
    assert item["text"] == "copyeditor 已加入组织「校样团队」。"
    assert item["target"] == {"kind": "org", "org": "group-directory", "tab": "members"}
    assert Reader(authority).request("status") == {"unseenCount": 1}


@pytest.mark.parametrize("owner, org_name", [("bob", "组" * 500), ("a" * 600, "Desk"), ("b" * 600, "组" * 500)],
                         ids=["long-org", "long-member", "long-both"])
def test_long_labels_do_not_break_a_notification_page(authority, owner, org_name):
    from mobe.core.app.application.messaging.notifications import member_joined

    member_joined(authority, org_name=org_name, org="group-long", member="user:" + owner,
                  added_at="2026-12-17T01:00:00Z")
    reader = Reader(authority)
    item, = reader.request("list")["items"]
    assert item["target"]["org"] == "group-long"
    assert 0 < len(item["text"]) <= 500
    assert item["text"].startswith(owner[:3]) and org_name[:3] in item["text"]
    path, = authority.state_dir.glob("notifications-*.sqlite3")
    with closing(sqlite3.connect(path)) as db, db:
        assert len(db.execute("SELECT body FROM join_text").fetchone()[0]) <= 500
        db.execute("UPDATE join_text SET body = ?", ("长" * 501,))
    old, = reader.request("list")["items"]
    assert len(old["text"]) <= 500 and old["target"] == item["target"]


@pytest.mark.parametrize("meta", [object(), None, RuntimeError("private detail")])
def test_optional_metadata_cannot_prevent_admission_notices(authority, meta):
    from mobe.core.app.application.messaging.notifications import member_joined

    class Directory:
        def space_meta(self, space):
            if isinstance(meta, Exception):
                raise meta
            return meta

    label = org_admission._notification_org_name(Directory(), "desk")
    assert label is None
    member_joined(authority, org_name=label, org="group-desk", member="user:bob",
                  added_at="2026-12-17T01:00:00Z")
    item, = Reader(authority).request("list")["items"]
    assert item["text"] == "bob 已加入组织，请查看成员名册。"


def test_unlabelled_membership_does_not_expose_identifiers(authority):
    join(authority, "group-hidden")
    item, = Reader(authority).request("list")["items"]
    assert item["text"] == "有新成员加入组织，请查看成员名册。"
    assert item["target"]["org"] == "group-hidden"


def test_old_notification_keeps_its_target_and_read_state(authority):
    reader = Reader(authority)
    reader.request("status")
    path, = authority.state_dir.glob("notifications-*.sqlite3")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE join_text")
        db.execute("INSERT INTO joins(event, org, at_ms, seen) VALUES ('old', 'group-old', 10, 1)")
    join(authority, "group-new")
    newest, old = reader.request("list")["items"]
    assert newest["unseen"] and not old["unseen"]
    assert old["target"]["org"] == "group-old"
    assert old["text"] == "有新成员加入组织，请查看成员名册。"


def test_bad_cursor_and_unavailable_storage_never_look_empty(authority):
    reader = Reader(authority)
    with pytest.raises(DaemonRequestError) as invalid:
        reader.request("list", cursor="broken")
    assert invalid.value.code == ipc_errors.INVALID_ARGUMENT
    reader.state_dir = authority.mobe_home / "settings.json"
    with pytest.raises(DaemonRequestError) as failed:
        reader.request("list")
    assert failed.value.code == ipc_errors.DAEMON_UNAVAILABLE


@pytest.mark.parametrize("field", ["owner", "user_id", "user_issuer"])
def test_account_switch_cannot_list_or_acknowledge_another_inbox(authority, field):
    join(authority, "group-private")
    other = Reader(authority)
    setattr(other, field, "another-" + getattr(other, field))
    assert other.request("list") == {"items": [], "nextCursor": None}
    assert other.request("status") == {"unseenCount": 0}
    assert other.request("seen", throughSeq=99) == {"unseenCount": 0}
    original = Reader(authority)
    assert original.request("status") == {"unseenCount": 1}
    assert original.request("list")["items"][0]["unseen"]


def test_failed_completion_is_silent_and_successful_retry_notifies_once(authority, monkeypatch):
    reader = Reader(authority)
    space, _ = _create_bound_org(authority, "group-retry")
    fields = dict(tailnet_id=space, space_id=space, invite_id="retry",
                  owner=BOB_UID, device_id="dev-1", peer=PEER_1)
    write = org_admission.write_redemption_record

    def fail_completion(path, record):
        if record["state"] == "completed":
            raise OSError("completion unavailable")
        write(path, record)

    with monkeypatch.context() as patch:
        patch.setattr(org_admission, "write_redemption_record", fail_completion)
        assert admit_org_member(authority, **fields) == "AUTHORITY_UNREACHABLE"
    assert reader.request("list")["items"] == []
    assert admit_org_member(authority, **fields) == ""
    assert admit_org_member(authority, **fields) == ""
    assert len(reader.request("list")["items"]) == 1


def test_opening_one_event_preserves_older_and_later_unseen_rows(authority):
    reader = Reader(authority)
    join(authority, "group-a")
    join(authority, "group-b")
    b, a = reader.request("list")["items"]
    join(authority, "group-c")
    other = Reader(authority)
    other.user_id = "another-" + other.user_id
    assert other.request("seen", eventId=b["id"]) == {"unseenCount": 0}
    assert reader.request("status") == {"unseenCount": 3}
    assert reader.request("seen", eventId=b["id"]) == {"unseenCount": 2}
    reopened = Reader(authority)
    assert reopened.request("seen", eventId=b["id"]) == {"unseenCount": 2}
    assert reopened.request("seen", eventId="absent") == {"unseenCount": 2}
    c, seen_b, unseen_a = reopened.request("list")["items"]
    assert [c["unseen"], seen_b["unseen"], unseen_a["unseen"]] == [True, False, True]
    assert seen_b["id"] == b["id"] and unseen_a == a
    assert reopened.request("seen", throughSeq=b["seq"]) == {"unseenCount": 1}
    assert reopened.request("list", unseenOnly=True)["items"] == [c]


def test_unseen_filter_precedes_pagination_and_keeps_the_full_history(authority):
    reader = Reader(authority)
    for org in ("group-first", "group-middle", "group-last", "group-newest"):
        join(authority, org)
    newest, last, middle, first = reader.request("list")["items"]
    for event in (newest, middle):
        reader.request("seen", eventId=event["id"])
    page = reader.request("list", unseenOnly=True, limit=1)
    assert page["items"] == [last] and page["nextCursor"]
    assert reader.request("list", unseenOnly=True, cursor=page["nextCursor"], limit=1) == {
        "items": [first], "nextCursor": None,
    }
    assert reader.request("status") == {"unseenCount": 2}
    reader.request("seen", throughSeq=newest["seq"])
    assert reader.request("list", unseenOnly=True) == {"items": [], "nextCursor": None}
    assert len(reader.request("list", unseenOnly=False)["items"]) == 4


@pytest.mark.parametrize("params", [
    {}, {"eventId": ""}, {"eventId": None}, {"eventId": 1}, {"throughSeq": 0},
    {"throughSeq": 2, "eventId": "one"}, {"throughSeq": 2, "eventId": None},
])
def test_seen_requires_exactly_one_valid_selector_and_never_falls_back_to_bulk(authority, params):
    reader = Reader(authority)
    join(authority, "group-remains")
    with pytest.raises(DaemonRequestError) as invalid:
        reader.request("seen", **params)
    assert invalid.value.code == ipc_errors.INVALID_ARGUMENT
    assert reader.request("status") == {"unseenCount": 1}
