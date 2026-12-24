"""Wire strings of the keys that used to be built outside ``KeySpace``.

Every literal is what the hand-built code produced before #1563 moved it, with
identities that need encoding.  A literal here changes only when the wire does.
"""

from __future__ import annotations

import pytest

from mobe.core.runtime.ports import KeySpace

A, ENCODED_A = "张 伟/*?#", "~5bygIOS8ny8qPyM"
B, ENCODED_B = "dev one", "~ZGV2IG9uZQ"


@pytest.mark.parametrize(
    ("builder", "arguments", "key"),
    [
        ("owner_direct", (A,), f"mobe/v1/owner-direct/v1/{ENCODED_A}"),
        ("direct_message", (A,), f"mobe/v1/dm/{ENCODED_A}"),
        ("group_channel", (A,), f"mobe/v1/group/v1/{ENCODED_A}"),
        ("user_device", (A, B), f"mobe/v1/user-device/{ENCODED_A}/{ENCODED_B}"),
        ("feed_read", (A,), f"mobe/v1/feed-read/{ENCODED_A}"),
        ("pac_workflow_request", (A, B), f"mobe/v1/pac-workflow/{ENCODED_A}/{ENCODED_B}/request"),
        ("pac_workflow_reply", (A, B, "0f9a"), f"mobe/v1/pac-workflow/{ENCODED_A}/{ENCODED_B}/reply/0f9a"),
        ("pac_workflow_reply_all", (A, B), f"mobe/v1/pac-workflow/{ENCODED_A}/{ENCODED_B}/reply/*"),
        ("actor_liveliness_all", (), "mobe/v1/liveliness/actor/*"),
        ("orgfs_announce_all", (), "mobe/v1/org/fs/announce/*"),
    ],
)
def test_builder_produces_the_old_wire_string(builder, arguments, key) -> None:
    assert getattr(KeySpace(), builder)(*arguments) == key


@pytest.mark.parametrize(
    ("key", "parsed"),
    [
        (f"mobe/v1/msg/status/{ENCODED_A}", (A, None)),
        (f"mobe/v1/msg/status/{ENCODED_A}/{ENCODED_B}", (A, B)),
    ],
)
def test_message_status_key_parses(key, parsed) -> None:
    assert KeySpace().parse_message_status(key) == parsed


@pytest.mark.parametrize(
    "key", ["mobe/v1/receipt/a/m", "mobe/v1/msg/status/", "mobe/v1/msg/status/a/b/c"]
)
def test_other_keys_are_not_message_status_keys(key) -> None:
    with pytest.raises(ValueError, match="not a delivery-status key"):
        KeySpace().parse_message_status(key)


@pytest.mark.parametrize(
    ("parser", "key", "parsed"),
    [
        ("parse_fetch_receipt", f"mobe/v1/fetch-receipt/{ENCODED_A}/{ENCODED_B}", (A, B)),
        ("parse_fetch_receipt", "mobe/v1/fetch-receipt/a", None),
        ("parse_fetch_receipt", "mobe/v1/fetch-receipt/a/", None),
        ("parse_fetch_receipt", "mobe/v1/receipt/a/m", None),
        ("parse_orgfs_announce", "mobe/v1/org/fs/announce/node-1", "node-1"),
        ("parse_orgfs_announce", "mobe/v1/org/fs/blob/node-1", None),
        ("parse_actor_liveliness", f"mobe/v1/liveliness/actor/{ENCODED_A}", A),
        ("parse_actor_liveliness", "mobe/v1/liveliness/actor/~", None),
        ("parse_actor_liveliness", "mobe/v1/liveliness/mailbox/node-1", None),
        ("parse_agent_teleport", f"mobe/v1/agent-teleport/{ENCODED_A}/chunk/op-1", [ENCODED_A, "chunk", "op-1"]),
        ("parse_agent_teleport", "mobe/v1/agent-teleport/node-1/chunk", None),
        ("parse_agent_teleport", "mobe/v1/feed-read/node-1/chunk/op-1", None),
    ],
)
def test_parser_reads_a_received_key(parser, key, parsed) -> None:
    assert getattr(KeySpace(), parser)(key) == parsed


@pytest.mark.parametrize(
    ("key", "accepted"),
    [
        (f"mobe/v1/pac-workflow/{ENCODED_A}/{ENCODED_B}/reply/0f9a", True),
        (f"mobe/v1/pac-workflow/{ENCODED_A}/{ENCODED_B}/reply/other", False),
        ("mobe/v1/feed-read/reply/0f9a", False),
    ],
)
def test_pac_workflow_reply_key_check(key, accepted) -> None:
    assert KeySpace().is_pac_workflow_reply(key, "0f9a") is accepted


@pytest.mark.parametrize("token", ["0f9a", A])
def test_a_built_pac_workflow_reply_key_is_accepted_for_its_token(token) -> None:
    keys = KeySpace()
    assert keys.is_pac_workflow_reply(keys.pac_workflow_reply(A, B, token), token)
