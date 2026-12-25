"""The shared length limit: its values, its check and the room above legal input."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

import pytest

from mobe.core.domain.cells.kinds.org.document import is_person_name
from mobe.core.app.correlation.availability_loud import unavailable_notice
from mobe.core.domain.messaging.inbox import InboxMessage, InboxService
from mobe.core.domain.messaging.interface import Alarm
from mobe.core.edge.api.request_catalog.conversations import CALLER_ERRORS, groups
from mobe.core.edge.api.request_catalog.message.consumer.specs import REPLY_SPEC
from mobe.core.edge.api.request_catalog.message.send.specs import MESSAGE_SEND_SPEC
from mobe.kernel import (
    DEVICE_ID_MAX_LENGTH,
    DaemonRequestError,
    canonical_agent_uri,
    canonical_user_uri,
    ipc_errors,
    is_valid_device_id,
    message_limits,
    mint_group_id,
    reply_message_id,
)


def test_the_values() -> None:
    assert (
        message_limits.ID_MAX_BYTES, message_limits.NAME_MAX_BYTES, message_limits.MENTIONS_MAX,
    ) == (1024, 2048, 256)


def test_the_longest_legal_values_leave_room_below_the_limits() -> None:
    account = "a" * 63 + "@" + "b" * 64
    device = "d" * DEVICE_ID_MAX_LENGTH
    actor = "w" * 128
    title = "\U0001f600" * 200
    assert is_person_name(account) and not is_person_name(account + "b")
    assert is_valid_device_id(device) and not is_valid_device_id(device + "d")

    user = canonical_user_uri(account)
    agent = canonical_agent_uri(account, device, actor)
    operation = "k" * 128
    send_key = f"{operation}:{agent}:0"
    request_id = InboxMessage.direct_request_id(agent, send_key)
    reply_key = f"reply:{reply_message_id(request_id)}"
    ids = {
        "account": account, "device": device, "user": user, "agent": agent,
        "sendKey": send_key, "requestId": request_id, "replyKey": reply_key,
        "seatKey": "agent-dm:" + "f" * 64 + ":" + "f" * 64,
        "group": mint_group_id(b"longest"), "entry": str(uuid5(NAMESPACE_URL, send_key)),
    }
    names = {"title": title, "displayName": actor, "account": account, "excerpt": "\U0001f600" * 120}

    assert max(len(value.encode()) for value in ids.values()) <= message_limits.ID_MAX_BYTES - 400
    assert max(len(value.encode()) for value in names.values()) <= message_limits.NAME_MAX_BYTES - 1200
    assert message_limits.overlong_field(ids=ids, names=names) is None


@pytest.mark.parametrize(("kind", "limit"), [("ids", 1024), ("names", 2048)])
def test_the_limit_counts_utf8_bytes(kind: str, limit: int) -> None:
    exact = "é" * (limit // 2)
    over = exact + "x"
    assert len(over) < limit

    assert message_limits.overlong_field(**{kind: {"field": exact}}) is None
    assert message_limits.overlong_field(**{kind: {"field": over}}) == ("field", limit + 1, limit)


def test_the_first_field_over_its_limit_is_named() -> None:
    found = message_limits.overlong_field(
        ids={"short": "a", "to": ["b", "c" * 1025], "later": "d" * 2000}
    )

    assert found is not None and (found.field, found.size) == ("to", 1025)


def test_the_number_and_size_of_mentions() -> None:
    assert message_limits.overlong_field(mentions=["m"] * 256) is None
    assert message_limits.overlong_field(mentions=["m"] * 257) == ("mentions", 257, 256)
    assert message_limits.overlong_field(mentions=["m" * 1025]) == ("mentions", 1025, 1024)


def test_values_that_are_not_text_are_left_to_their_owner() -> None:
    assert message_limits.overlong_field(ids={"a": None, "b": 7, "c": {}}, mentions={"m": "m" * 2000}) is None
    assert message_limits.overlong_field(mentions=7) is None
    assert message_limits.overlong_field(mentions="m" * 2000) == ("mentions", 2000, 1024)


def test_the_refusal_names_the_field_and_its_limit() -> None:
    with pytest.raises(DaemonRequestError) as refused:
        message_limits.check_lengths(names={"title": "t" * 2049})

    assert refused.value.code == ipc_errors.INVALID_ARGUMENT
    assert refused.value.data == {"field": "title", "maxBytes": 2048}


def test_the_refusal_of_too_many_mentions() -> None:
    with pytest.raises(DaemonRequestError) as refused:
        message_limits.check_lengths(mentions=["m"] * 257)

    assert refused.value.data == {"field": "mentions", "maxItems": 256}


def test_an_identifier_the_daemon_adds_to_is_checked_as_it_will_cross() -> None:
    message_limits.check_derived_id("messageId", "m" * 1018, added="reply:")

    with pytest.raises(DaemonRequestError) as refused:
        message_limits.check_derived_id("messageId", "m" * 1019, added="reply:")

    assert refused.value.data == {"field": "messageId", "maxBytes": 1018}


@pytest.mark.parametrize("spec", [
    MESSAGE_SEND_SPEC, REPLY_SPEC, groups.CONVERSATIONS_CREATE_SPEC, groups.CONVERSATIONS_GROUP_CREATE_SPEC,
    groups.CONVERSATIONS_MEMBERS_ADD_SPEC, groups.CONVERSATIONS_MEMBERS_REMOVE_SPEC,
    groups.CONVERSATIONS_POST_SPEC, groups._ADMISSION,
], ids=lambda spec: spec.name)
def test_each_method_declares_the_refusal_data(spec) -> None:
    (refusal,) = [error for error in spec.errors if error.code == ipc_errors.INVALID_ARGUMENT]

    assert set(message_limits.REFUSAL_PROPERTIES) <= set(refusal.data_schema["properties"])


@pytest.mark.parametrize("spec", [
    groups.CONVERSATIONS_CREATE_SPEC, groups.CONVERSATIONS_GROUP_CREATE_SPEC, groups.CONVERSATIONS_MEMBERS_ADD_SPEC,
    groups.CONVERSATIONS_MEMBERS_REMOVE_SPEC, groups.CONVERSATIONS_POST_SPEC, groups._ADMISSION,
], ids=lambda spec: spec.name)
def test_the_refusal_data_keeps_the_rules_of_the_earlier_fields(spec) -> None:
    (refusal,) = [error for error in spec.errors if error.code == ipc_errors.INVALID_ARGUMENT]
    (earlier,) = [error for error in CALLER_ERRORS if error.code == ipc_errors.INVALID_ARGUMENT]
    added = message_limits.REFUSAL_PROPERTIES

    assert {
        name: rule for name, rule in refusal.data_schema["properties"].items() if name not in added
    } == earlier.data_schema["properties"]


def test_a_message_id_leaves_room_for_every_addition() -> None:
    longest = "m" * message_limits.MESSAGE_ID_MAX_BYTES
    budget = "9" * 20
    identifiers = [
        f"{prefix}{longest}" for prefix in (
            "reply:", "reply-reminder:", "target-unresolved:", "inbox-ttl-expired:", "sender-rejected:",
            "workflow:", "workflow-escalate:", "local-copy:", "availability-loud:",
            "availability-loud:unavailable:", "availability-loud:no-progress:",
        )
    ]
    identifiers.append(f"progress:{longest}:{budget}")

    assert message_limits.MESSAGE_ID_MAX_BYTES == 960
    assert max(len(value.encode()) for value in identifiers) <= message_limits.ID_MAX_BYTES


def test_the_prefixes_do_not_stack_across_replies() -> None:
    message_id = "m" * message_limits.MESSAGE_ID_MAX_BYTES
    for _ in range(3):
        key = f"reply:{message_id}"
        assert len(key.encode()) <= message_limits.ID_MAX_BYTES
        message_id = reply_message_id(message_id)
        assert len(message_id) == 36


@pytest.mark.parametrize("message_id", ["m" * 36, "m" * 960])
def test_a_key_that_fits_is_unchanged_and_a_longer_one_is_bounded(message_id: str) -> None:
    head = f"alarm:{message_id}"
    room = message_limits.ID_MAX_BYTES - len(head) - 1
    fits, over = "r" * room, "r" * (room + 1)

    assert room >= 57
    assert message_limits.bounded_key(head, fits) == f"{head}:{fits}"
    bounded = message_limits.bounded_key(head, over)
    assert len(bounded.encode()) == len(head) + 33 <= message_limits.ID_MAX_BYTES
    assert bounded != message_limits.bounded_key(head, over + "r")
    assert bounded == message_limits.bounded_key(head, over)


def test_a_local_alarm_notice_bounds_its_key() -> None:
    stored: list[InboxMessage] = []
    service = SimpleNamespace(
        node_id="node-1", _now_ms=lambda: 1, _agent_node=lambda _sender: "node-1",
        receive_system_notice=lambda notice: stored.append(notice) or True,
    )
    alarm = Alarm(
        correlation_id="m-1", message_id="m-1", conversation_id="c", sender="agent:op:node-1:a",
        recipient="agent:op:node-2:b", reason="r" * 4000, audience="agent",
    )

    assert InboxService._deliver_system_notice(service, alarm, "text")

    assert len(stored[0].idempotency_key.encode()) <= message_limits.ID_MAX_BYTES


def test_an_availability_notice_bounds_its_key() -> None:
    identity = SimpleNamespace(
        delivery_id="d-1", attempt_id="d-1#1", generation=1, sender="agent:op:node-2:asker",
        worker="agent:op:node-1:worker", harness="h", observed_at_ms=1, conversation_id="c",
    )

    notice = unavailable_notice(
        identity, failure_code="F" * 2000, terminal=True, attempts=1, max_attempts=1,
    )

    assert len(notice.idempotency_key.encode()) <= message_limits.ID_MAX_BYTES
