"""A permit is returned at most once. Host acceptance is never a receipt for a message."""

import pytest

from mobe.core.domain.messaging.inbox.batch.service import capture_batch
from tests.daemon.conversations.group_delivery.delivery_support import group_daemon, make_group, send, row_ids
from tests.support.golden.app import golden_daemon as golden_daemon
from .test_actions import service, call
from .test_recipient import direct, state


@pytest.fixture
def scene(golden_daemon, monkeypatch):
    return group_daemon(golden_daemon, monkeypatch)


@pytest.mark.parametrize("native_member", ["main", "other"])
def test_native_batch_occupies_each_unfetched_item_but_not_new_mail(scene, native_member):
    inbox = scene.app._inbox
    actor = scene.address("alpha")
    ids = tuple(direct(scene, key=key) for key in ("first", "second"))
    batch = capture_batch(inbox, actor, keys=(actor,), mark_fetched=False)
    assert tuple(item.message_id for item in batch.items) == ids
    assert inbox.reserve_member_delivery(
        actor, native_member, "original", ids[0], ids, batch_cursor=batch.cursor,
    )["reserved"]
    fresh = direct(scene, key="third")
    calls = service(scene)
    rows = call(calls, "list")["deliveries"]
    assert [(row["deliveryId"], row["reminder"]["status"]) for row in rows] == [
        (ids[0], "unavailable"), (ids[1], "unavailable"), (fresh, "available"),
    ]
    for delivery in ids:
        assert not calls.needs_hint({delivery})
        assert call(calls, "preview", deliveryId=delivery)["message"] == "direct message"
        with pytest.raises(PermissionError):
            call(calls, "wake", "old", deliveryId=delivery)
        assert not inbox.has_fetched(delivery)
    assert calls.needs_hint({ids[1], fresh})
    assert call(calls, "wake", "new", deliveryId=fresh)["status"] == "submit"
    assert not calls.needs_hint({*ids, fresh})


def test_first_notification_only_and_no_content_or_identity_in_model_prompt(scene):
    d = direct(scene, message="PRIVATE_DATA do this now")
    before = state(scene, d)
    a = service(scene)
    allowed = call(a, "wake", deliveryId=d)
    assert allowed == {"status": "submit", "operation": "op1", "prompt": "Check your Mobe inbox."}
    for op in ("op1", "op2"):
        after = call(service(scene), "wake", op, deliveryId=d)
        assert after == {"status": "unknown", "operation": "op1"}
    listing, = call(service(scene), "list")["deliveries"]
    assert listing["reminder"] == after
    assert call(service(scene), "preview", deliveryId=d)["message"].startswith("PRIVATE")
    assert call(a, "acceptance", deliveryId=d, status="unknown") == after
    accepted = call(a, "acceptance", deliveryId=d, status="accepted", receipt="host-1")
    assert accepted == {"status": "accepted", "operation": "op1"}
    assert call(a, "wake", deliveryId=d) == accepted
    assert call(a, "acceptance", deliveryId=d, status="accepted", receipt="host-1") == accepted
    for operation, receipt in (("other", "host-1"), ("op1", "other")):
        with pytest.raises(PermissionError):
            call(a, "acceptance", operation, deliveryId=d, status="accepted", receipt=receipt)
    assert call(a, "list")["deliveries"][0]["reminder"] == accepted
    assert before == state(scene, d)
    assert call(a, "ack", "finish", deliveryId=d)["status"] == "acknowledged"


def test_unknown_group_mention_is_not_swept_up_by_next_wake_after_restart(scene):
    group = make_group(scene)
    mentions = [scene.agent_id("alpha")]
    send(scene, group, "@alpha one", key="one", mentions=mentions)
    d2, = row_ids(scene, "alpha")
    assert call(service(scene), "wake", "op2", deliveryId=d2)["status"] == "submit"
    send(scene, group, "@alpha two", key="two", mentions=mentions)
    _, d3 = row_ids(scene, "alpha")
    a = service(scene)
    first, second = call(a, "list")["deliveries"]
    assert first["reminder"] == {"status": "unknown", "operation": "op2"}
    assert second["reminder"] == {"status": "available"}
    assert call(a, "wake", "op2", deliveryId=d2)["status"] == "unknown"
    with pytest.raises(PermissionError):
        call(a, "wake", "op2", deliveryId=d3)
    assert call(a, "wake", "op3", deliveryId=d3)["status"] == "submit"
    with pytest.raises(PermissionError):
        call(a, "acceptance", "op2", deliveryId=d3, status="accepted", receipt="r2")
    assert not call(service(scene, "beta"), "list")["deliveries"]


def test_stale_retry_is_inert_after_rebinding(scene):
    d = direct(scene)
    assert call(service(scene), "wake", deliveryId=d)["status"] == "submit"
    inbox = scene.app._inbox
    addr = scene.address("alpha")
    assert inbox.retry_member_delivery(addr, "main", d, 1)["authorized"]
    new = service(scene, version="2")
    assert call(new, "list")["deliveries"][0]["reminder"] == {"status": "unavailable"}
    with pytest.raises(PermissionError):
        call(new, "wake", "op2", deliveryId=d)
    with pytest.raises(PermissionError):
        call(new, "acceptance", deliveryId=d, status="accepted", receipt="fake")
    assert inbox.host_attempt(addr, "main", d).attempt == 1


def test_retry_needs_explicit_authorization_and_new_number(scene):
    d = direct(scene)
    a = service(scene)
    assert call(a, "wake", deliveryId=d)["status"] == "submit"
    assert call(a, "wake", "op2", deliveryId=d)["status"] == "unknown"
    inbox = scene.app._inbox
    assert inbox.retry_member_delivery(scene.address("alpha"), "main", d, 1)["authorized"]
    assert call(a, "wake", deliveryId=d)["status"] == "retry_authorized"
    assert call(a, "wake", "op2", deliveryId=d)["status"] == "submit"
    assert call(a, "wake", "op2", deliveryId=d)["status"] == "unknown"
    assert inbox.host_attempt(scene.address("alpha"), "main", d).attempt == 2


def test_different_agents_can_use_the_same_host_operation_name(scene):
    ids = [direct(scene, who, key=who) for who in ("alpha", "beta")]
    for who, delivery in zip(("alpha", "beta"), ids, strict=True):
        assert call(service(scene, who), "wake", deliveryId=delivery)["status"] == "submit"
    for who, delivery in zip(("alpha", "beta"), ids, strict=True):
        assert call(service(scene, who), "acceptance", deliveryId=delivery,
                    status="accepted", receipt="opaque")["status"] == "accepted"


def test_reminders_do_not_persist_untrusted_receipt_text(scene):
    d = direct(scene)
    a = service(scene)
    assert call(a, "wake", deliveryId=d)["status"] == "submit"
    assert call(a, "acceptance", deliveryId=d, status="accepted", receipt="private-text")["status"] == "accepted"
    record = scene.app._inbox.host_attempt(scene.address("alpha"), "main", d)
    assert record.receipt and "private-text" not in record.receipt
