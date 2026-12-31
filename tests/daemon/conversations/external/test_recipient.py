"""The host sees addressed, currently authorized deliveries without consuming them."""

from dataclasses import replace

import pytest

from tests.daemon.conversations.group_delivery.delivery_support import (
    group_daemon, group_rows, handle, make_group, row_ids, send,
)
from tests.support.golden.app import SESSIONS, golden_daemon as golden_daemon


@pytest.fixture
def scene(golden_daemon, monkeypatch):
    return group_daemon(golden_daemon, monkeypatch)


def view(scene, who="alpha"):
    from mobe.core.app.application.messaging.inbox_surface.external import MemberInbox

    return MemberInbox(scene.app, scene.address(who), SESSIONS[who])


def direct(scene, target="alpha", *, key="dm-one", message="direct message"):
    sent = handle(scene, "message.send", "gamma", to=[scene.address(target)], idempotencyKey=key,
                  message=message, summary="a summary")
    return sent["messageId"]


def state(scene, delivery):
    inbox = scene.app._inbox
    return (
        inbox.consumption_state(delivery), inbox.has_fetched(delivery),
        inbox.outbox_item_for_message(delivery), inbox.pending_messages(scene.address("alpha")),
        inbox.list_progress_events(scene.address("gamma"), delivery_id=delivery),
    )


def test_preview_direct_has_no_side_effects_or_cross_recipient_oracle(scene):
    delivery = direct(scene)
    before = state(scene, delivery)
    assert before[1] is False
    a, b = view(scene), view(scene, "beta")
    listing = a.page()
    assert listing["cursor"] is None
    row, = listing["deliveries"]
    assert row["deliveryId"] == delivery
    assert row["to"] == scene.address("alpha")
    assert row["kind"] == "direct"
    assert "summary" not in row and "message" not in row and "from" not in row
    for _ in range(2):
        actual = a.preview(delivery)
        assert actual["message"] == "direct message"
        assert actual["from"] == scene.address("gamma")
        assert actual["untrusted"] is True
    assert not b.page()["deliveries"]
    for which, number in ((b, delivery), (a, "missing")):
        with pytest.raises(PermissionError, match="Delivery unavailable"):
            which.preview(number)
    assert before == state(scene, delivery)


def test_two_selectors_and_plain_text_and_group_reply_target(scene):
    group = make_group(scene)
    a, b = view(scene), view(scene, "beta")
    send(scene, group, "@alpha", key="typed")
    assert not a.page()["deliveries"]
    mentions = [scene.agent_id("alpha")]
    ids = []
    for key in ("first", "second"):
        scene.daemon.clock.advance(1)
        ids.append(send(scene, group, "@alpha", key=key, mentions=mentions)["messageId"])
    rows = row_ids(scene, "alpha")
    assert len(set(rows)) == 2
    before = [state(scene, d) for d in rows]
    deliveries = a.page()["deliveries"]
    assert [d["deliveryId"] for d in deliveries] == rows
    assert [d["groupMessageId"] for d in deliveries] == ids
    assert not b.page()["deliveries"]
    for delivery, post in zip(rows, ids, strict=True):
        actual = a.preview(delivery)
        assert actual["kind"] == "mention"
        assert actual["conversationId"] == group
        assert actual["groupMessageId"] == post
        assert actual["message"] == "@alpha"
        with pytest.raises(PermissionError):
            b.preview(delivery)
        with pytest.raises(PermissionError):
            a.preview(post)
    assert before == [state(scene, d) for d in rows]


def test_removed_then_rejoined_cannot_preview_old_delivery(scene):
    group = make_group(scene)
    alpha = scene.agent_id("alpha")
    send(scene, group, "old", key="prior", mentions=[alpha])
    delivery, = row_ids(scene, "alpha")
    a = view(scene)
    assert a.preview(delivery)["message"] == "old"
    handle(scene, "conversations.members.remove", conversationId=group, memberId=alpha, idempotencyKey="drop")
    assert not a.page()["deliveries"]
    with pytest.raises(PermissionError):
        a.preview(delivery)
    handle(scene, "conversations.members.add", conversationId=group, member="alpha", idempotencyKey="back")
    assert not a.page()["deliveries"]
    with pytest.raises(PermissionError):
        a.preview(delivery)


def test_row_must_correspond_to_original_post_and_recipient(scene):
    group = make_group(scene)
    send(scene, group, "original", key="orig", mentions=[scene.agent_id("alpha")])
    row, = group_rows(scene, "alpha")
    a = view(scene)
    for altered in (replace(row, message_id="wrong"), replace(row, payload=b'{}'),
                    replace(row, recipient=scene.address("beta"))):
        assert a.project(altered) is None
    assert a.project(replace(row, payload=row.payload.replace(b"original", b"substitute")))["message"] == "original"


def test_cursor_is_recipient_scoped_and_stale_cursor_does_not_skip(scene, monkeypatch):
    import mobe.core.app.application.messaging.inbox_surface.external.projection as projection

    monkeypatch.setattr(projection, "PAGE_SIZE", 1)
    one = direct(scene)
    two = direct(scene, key="dm-two")
    a = view(scene)
    page = a.page()
    assert page["deliveries"][0]["deliveryId"] == one
    cursor = page["cursor"]
    assert cursor and cursor != one
    assert a.page(cursor)["deliveries"][0]["deliveryId"] == two
    with pytest.raises(PermissionError, match="Restart"):
        view(scene, "beta").page(cursor)
    assert handle(scene, "message.ack", "alpha", messageId=one)["acknowledged"]
    with pytest.raises(PermissionError, match="Restart"):
        a.page(cursor)
    with pytest.raises(PermissionError):
        a.preview(one)
    assert a.page()["deliveries"][0]["deliveryId"] == two


@pytest.mark.parametrize("address", ["alpha", "user:somebody", "agent:legacy:machine:alpha"])
def test_only_an_existing_ordinary_agent_is_a_recipient(scene, address):
    from mobe.core.app.application.messaging.inbox_surface.external import MemberInbox

    with pytest.raises(PermissionError):
        MemberInbox(scene.app, address, SESSIONS["alpha"])

def test_a_valid_b_session_cannot_select_a_as_its_viewer(scene):
    from mobe.core.app.application.messaging.inbox_surface.external import MemberInbox
    from mobe.kernel import DaemonRequestError

    delivery = direct(scene)
    a = MemberInbox(scene.app, scene.address("alpha"), SESSIONS["beta"])
    with pytest.raises((PermissionError, DaemonRequestError)):
        a.preview(delivery)
    assert not scene.app._inbox.has_fetched(delivery)
