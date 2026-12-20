"""Owner recovery uses durable conversation records without replaying deliveries."""

from dataclasses import replace
import hashlib
import json
from types import SimpleNamespace

import pytest

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.domain.messaging.conversations import (
    BlockStore, ConversationRecorder, RecordEntry, RecordStore, RecordUnavailable,
    conversation_cell_id, direct_key,
)
from mobe.core.domain.messaging.conversations.record import entry_key
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.kernel import canonical_agent_uri
from tests.daemon.conversations.conversation_support import Log

USER = "user:u.ou_" + "a" * 32
AGENT = canonical_agent_uri("alice", "d." + "b" * 32, "a." + "a" * 26)
OWNER = "user:alice"
CHAT = "dc." + "c" * 26
THREAD = direct_key(AGENT, USER).id
DOC = conversation_cell_id(OWNER, THREAD, CHAT)


def make_home(root):
    fs = LocalOrgFs(
        author=OWNER,
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry),
    )
    space = fs.create_space("home").space_id
    commits = []
    blocks = BlockStore(fs=lambda: fs, space_for=lambda _: space, on_commit=commits.append)
    store = RecordStore(root / "conversation-records.sqlite3")
    recorder = ConversationRecorder(
        feed=object(), authority=lambda: OWNER, blocks=blocks, store=store,
        thread_id_for=lambda a, b: direct_key(a, b).id, logger=Log(),
    )
    return SimpleNamespace(
        fs=fs, space=space, commits=commits, blocks=blocks, store=store, recorder=recorder,
    )


@pytest.fixture
def pair(tmp_path):
    a, b = (make_home(tmp_path / name) for name in ("a", "b"))
    try:
        yield a, b
    finally:
        for home in a, b:
            home.recorder.close()
            assert home.fs.close_effects()


def entry(position, *, text="original", author=AGENT, recipient=USER, via="session"):
    body = json.dumps({"message": text, "topic": None, "origin": {"via": via}}).encode()
    sha = hashlib.sha256(body).hexdigest()
    return RecordEntry(
        key=entry_key("inbox", position, sha), source="inbox", position=position,
        message_id=f"sample-{position}", conversation_id=CHAT, thread_id=THREAD, cell_id=DOC,
        sender=author, recipient=recipient, intent="request", created_at_ms=100 + position,
        recorded_at_ms=200 + position, payload_sha256=sha, body=body,
    )


def record(home, item, *, committed=True):
    ref, _ = home.blocks.append(OWNER, item.cell_id, [item])[item.key]
    home.store.mark("inbox", item.position, item.payload_sha256, "granted", now_ms=300,
                    cell_id=item.cell_id, ref=ref.encode())
    if committed:
        home.store.set_cursor("inbox", item.position)


def doc(home):
    contents, _ = home.fs.read_text(home.space, f"conversations/{DOC}.blocks")
    return {key: json.loads(value) for key, value in json.loads(contents).items()}


def test_committed_owner_page_without_inbox_or_relay(pair):
    a, b = pair
    record(a, entry(1))
    record(a, entry(2, author=USER, recipient=AGENT, via="operator"))
    record(a, entry(3), committed=False)
    page = a.recorder.owner_history(USER, after=0)
    assert [i for i, _ in page] == [1, 2]
    assert a.recorder.owner_history(USER, after=2) == ()
    for _, item in page:
        assert item["agent"] == AGENT
        assert not {"position", "space", "ref", "cellId", "key", "threadId"}.intersection(item)
        b.recorder.recover_owner_message(USER, AGENT, item)
        b.recorder.recover_owner_message(USER, AGENT, item)
    result = doc(b)
    assert set(result) == {"sample-1", "sample-2"}
    assert result["sample-1"]["sender"] == result["sample-2"]["recipient"] == AGENT
    assert all(row["source"] == "owner-history" and "sources" not in row for row in result.values())
    assert b.commits == [DOC, DOC]
    assert b.recorder.owner_history(USER, after=0) == ()
    assert b.store.cursor("inbox") == b.store.cursor("sender_copies") == 0


def test_batch_is_bounded_and_never_passes_feed_commit(pair):
    a, _ = pair
    for i in range(1, 20):
        record(a, entry(i))
    assert len(a.recorder.owner_history(USER, after=0)) == 16
    assert [p for p, _ in a.recorder.owner_history(USER, after=16)] == [17, 18, 19]


@pytest.mark.parametrize("changed", [
    {"sender": USER}, {"recipient": "user:bob"}, {"message_class": "system"},
    {"redacted": True}, {"body": b"replaced"}, {"thread_id": "t.wrong"},
    {"conversation_id": "g." + "a" * 26}, {"sender": "agent:alice:old:name"},
])
def test_unrelated_or_damaged_rows_never_leave_home(pair, changed):
    a, _ = pair
    record(a, replace(entry(1), **changed))
    record(a, entry(2))
    page = a.recorder.owner_history(USER, after=0)
    assert page[0] == (1, None)
    assert page[1][1]["messageId"] == "sample-2"


def test_matching_delivery_is_unchanged_and_conflict_never_overwrites(pair):
    a, b = pair
    record(a, entry(1))
    record(a, entry(2))
    record(b, entry(1))
    record(b, entry(2, text="local"))
    before = doc(b)
    (_, first), (_, second) = a.recorder.owner_history(USER, after=0)
    b.recorder.recover_owner_message(USER, AGENT, first)
    with pytest.raises(RecordUnavailable):
        b.recorder.recover_owner_message(USER, AGENT, second)
    assert doc(b) == before
    assert b.commits == [DOC, DOC]


def test_delivery_after_recovery_keeps_one_body_and_local_grant_reference(pair):
    a, b = pair
    record(a, entry(1))
    packet = a.recorder.owner_history(USER, after=0)[0][1]
    b.recorder.recover_owner_message(USER, AGENT, packet)
    incoming = entry(1)
    stored = b.blocks.append(OWNER, DOC, [incoming])
    assert b.blocks.read(stored[incoming.key][0]).body == incoming.body
    assert doc(b)["sample-1"]["sources"][0]["key"] == incoming.key
    assert b.commits == [DOC]


@pytest.mark.parametrize("incoming", [
    entry(1, text="actual"),
    entry(1, author=USER, recipient=AGENT, via="operator"),
    replace(entry(1), created_at_ms=303),
    entry(1).placeholder("redacted"),
])
def test_late_native_delivery_takes_precedence_over_provisional_history(pair, incoming):
    a, b = pair
    record(a, entry(1))
    packet = a.recorder.owner_history(USER, after=0)[0][1]
    b.recorder.recover_owner_message(USER, AGENT, packet)
    ref, actual = b.blocks.append(OWNER, DOC, [incoming])[incoming.key]
    assert actual == incoming == b.blocks.read(ref)
    assert doc(b) == {"sample-1": incoming.to_json()}
    assert b.commits == [DOC, DOC]
    with pytest.raises(RecordUnavailable):
        b.recorder.recover_owner_message(USER, AGENT, packet)
    assert b.blocks.read(ref) == incoming


def test_confirmed_history_keeps_prior_native_reference_on_later_identifier_reuse(pair):
    a, b = pair
    record(a, entry(1))
    packet = a.recorder.owner_history(USER, after=0)[0][1]
    b.recorder.recover_owner_message(USER, AGENT, packet)
    ref, original = b.blocks.append(OWNER, DOC, [entry(1)])[entry(1).key]
    other = replace(entry(2, text="conflict"), message_id="sample-1")
    b.blocks.append(OWNER, DOC, [other])
    assert b.blocks.read(ref) == original
    assert b.commits == [DOC]


def test_interrupted_record_read_keeps_receiver_and_cursor_unchanged(pair, monkeypatch):
    a, b = pair
    record(a, entry(1))
    with monkeypatch.context() as patch:
        patch.setattr(a.blocks, "read", lambda ref: None)
        with pytest.raises(RecordUnavailable):
            a.recorder.owner_history(USER, after=0)
    sample = a.recorder.owner_history(USER, after=0)[0][1]
    with pytest.raises(ValueError):
        b.recorder.recover_owner_message("user:u.ou_" + "b" * 32, AGENT, sample)
    assert not b.commits
    b.recorder.recover_owner_message(USER, AGENT, sample)
    assert list(doc(b)) == ["sample-1"]


@pytest.mark.parametrize("bad", [
    {"extra": 1}, {"user": "user:bob"}, {"agent": "agent:alice:legacy:peer"},
    {"conversationId": "g." + "b" * 26}, {"body": "YQ=="}, {"messageId": "edit:sample"},
    {"createdAtMs": True}, {"intent": "system"}, {"payloadSha256": "0" * 64},
])
def test_malformed_replica_cannot_create_a_record(pair, bad):
    a, b = pair
    record(a, entry(1))
    packet = a.recorder.owner_history(USER, after=0)[0][1]
    with pytest.raises(ValueError):
        b.recorder.recover_owner_message(USER, AGENT, {**packet, **bad})
    assert not b.commits
