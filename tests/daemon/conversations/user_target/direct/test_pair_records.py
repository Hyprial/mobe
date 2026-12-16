"""Both sides of a private user conversation share one cell."""

from types import SimpleNamespace

from mobe.core.domain.messaging.conversations.ids import default_conversation_id, endpoint_key
from mobe.core.domain.messaging.conversations.read import conversation_heads


ALICE = "user:u.ou_" + "a" * 32
BOB = "user:u.ou_" + "b" * 32


def test_same_cell_and_opposite_peers_for_two_human_users():
    cid = default_conversation_id(endpoint_key(ALICE), endpoint_key(BOB))
    group = SimpleNamespace(
        conversation_id=cid, sender=ALICE, recipient=BOB, thread_id=None,
        last_created_at_ms=5, last_message_id="id", messages=1,
    )
    def heads(me, owner):
        head, = conversation_heads([group], participant=me, authority=owner, thread_key=lambda a, b: None)
        return head

    left, right = heads(ALICE, "user:alice"), heads(BOB, "user:bob")
    assert left.conversation_id == right.conversation_id
    assert left.kind == right.kind == "user"
    assert (left.peer, right.peer) == (BOB, ALICE)
