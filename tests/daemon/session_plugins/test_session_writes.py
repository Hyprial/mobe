"""Exercise the session host against production message and edit paths with an isolated generator."""


from mobe.core.app.session_plugins import RecapDraft
from mobe.kernel import HookEvent
from tests.daemon.conversations.group_messages.group_message_support import (
    OWNER, deliver_row, group_daemon, handle, make_group, messages, send,
)
from tests.support.golden.app import golden_daemon as golden_daemon


def _turn(agent, conversation, turn_id, sender=OWNER):
    return HookEvent(
        event="turn.completed", kind="observe", emitted_at_ms=100, seq=1, source="daemon.turns",
        actor=agent, payload={
            "conversation": conversation, "deliveryId": turn_id, "turnId": turn_id,
            "sender": sender, "startedAtMs": 80, "endedAtMs": 100, "status": "completed",
        },
    )


def _host(app, generate):
    from types import SimpleNamespace

    from mobe.core.app.application.wiring.delivery_hooks import wire_session_writes

    observers = []
    app._recap_generator = generate
    hooks = SimpleNamespace(register_consumer=lambda _name, observer, _events: observers.append(observer))
    wire_session_writes(app, daemon_hooks=hooks, inbox=app._inbox)
    host = app._session_plugins
    assert observers == [host]
    return host


def test_one_group_recap_rewrites_after_restart_without_summarizing_its_own_work(
    golden_daemon, monkeypatch,
):
    boot = group_daemon(golden_daemon, monkeypatch)
    group = make_group(boot)
    actor = boot.address("alpha")
    requests = []

    def generate(request):
        requests.append((request.previous_body, [item.body for item in request.new_messages]))
        return RecapDraft(f"round {len(requests)}", ("review",))

    send(boot, group, "human recap", key="manual", kind="recap")
    first = send(boot, group, "first", key="one")
    deliver_row(boot, group, first["messageId"], "alpha", row_id="turn-1")
    host = _host(boot.app, generate)
    try:
        host.observe(_turn(actor, group, "turn-1"))
        host.observe(_turn(actor, group, "turn-1"))
        assert host.wait_idle()
        assert requests == [(None, ["first"])]
        result = messages(boot, group)
        assert len(result) == 3
        block = result[-1]
        assert block["kind"] == "recap"
        assert block["author"] == boot.agent_id("alpha")
        assert block["message"] == "round 1"
        assert "editedAtMs" not in block
    finally:
        assert host.close()
        boot.app._session_plugins = None
    host = _host(boot.app, generate)
    try:
        host.observe(_turn(actor, group, "turn-1"))
        assert host.wait_idle()
        assert len(requests) == 1
        second = send(boot, group, "second", key="two")
        deliver_row(boot, group, second["messageId"], "alpha", row_id="turn-2")
        host.observe(_turn(actor, group, "turn-2"))
        assert host.wait_idle()
        assert requests[-1] == ("round 1", ["second"])
        recaps = [item for item in messages(boot, group) if item["kind"] == "recap"]
        assert [item["message"] for item in recaps] == ["human recap", "round 2"]
        assert recaps[1]["blockId"] == block["blockId"]
    finally:
        assert host.close()


def test_recap_generation_pauses_while_published_without_advancing_coverage(golden_daemon, monkeypatch):
    boot = group_daemon(golden_daemon, monkeypatch)
    group = make_group(boot)
    actor = boot.address("alpha")
    batches = []

    def generate(request):
        batches.append([row.body for row in request.new_messages])
        return RecapDraft(f"round {len(batches)}", ("review",))

    host = _host(boot.app, generate)

    def deliver(key):
        mid = send(boot, group, key, key=key)["messageId"]
        deliver_row(boot, group, mid, "alpha", row_id=key)
        host.observe(_turn(actor, group, key))
        assert host.wait_idle()

    try:
        deliver("first")
        block = messages(boot, group)[-1]
        assert block["message"] == "round 1"
        ref = {"conversationId": group, "blockId": block["blockId"]}
        handle(boot, "feed.blocks.publish", OWNER, **ref, published=True)
        deliver("during")
        assert batches == [["first"]]
        assert handle(boot, "feed.blocks.get", OWNER, **ref)["item"]["message"] == "round 1"
        handle(boot, "feed.blocks.publish", OWNER, **ref, published=False)
        deliver("after")
        assert batches == [["first"], ["during", "after"]]
        [recap] = [item for item in messages(boot, group) if item["kind"] == "recap"]
        assert recap["blockId"] == ref["blockId"] and recap["message"] == "round 2"
    finally:
        assert host.close()


def test_nonmember_cannot_read_or_trigger_generation(golden_daemon, monkeypatch):
    boot = group_daemon(golden_daemon, monkeypatch)
    group = make_group(boot)
    first = send(boot, group, "members only", key="one")
    deliver_row(boot, group, first["messageId"], "gamma", row_id="excluded")
    requests = []
    host = _host(boot.app, requests.append)
    try:
        host.observe(_turn(boot.address("gamma"), group, "excluded"))
        assert host.wait_idle()
        assert not requests
        assert len(messages(boot, group)) == 1
    finally:
        assert host.close()


def test_direct_plugin_binds_original_peer_and_excludes_other_conversations(golden_daemon, monkeypatch):
    from tests.daemon.conversations.document.document_support import ALPHA, BETA, GAMMA, cell_of, record_daemon

    boot = record_daemon(golden_daemon, monkeypatch)
    did = boot.send(ALPHA, BETA, "design", "shared")
    boot.send(GAMMA, BETA, "design", "private")
    boot.settle()
    requests = []

    def generate(request):
        requests.append([item.body for item in request.new_messages])
        return RecapDraft("shared summary")

    host = _host(boot.app, generate)
    try:
        host.observe(_turn(BETA, "design", did, sender=ALPHA))
        assert host.wait_idle()
        boot.settle()
        assert requests == [["body shared"]]
        entries = boot.history(ALPHA, cell_of(ALPHA, BETA, "design"))["entries"]
        assert [e["kind"] for e in entries] == ["message", "recap"]
        assert entries[-1]["message"] == "shared summary"
        assert len(boot.history(GAMMA, cell_of(GAMMA, BETA, "design"))["entries"]) == 1
    finally:
        assert host.close()

def test_removal_during_generation_leaves_original_group_unchanged(golden_daemon, monkeypatch):
    boot = group_daemon(golden_daemon, monkeypatch)
    group = make_group(boot)
    first = send(boot, group, "first", key="one")
    deliver_row(boot, group, first["messageId"], "alpha", row_id="during-removal")
    called = []

    def generate(request):
        called.append(request.agent_id)
        boot.call("conversations.members.remove", conversationId=group,
                  memberId=boot.agent_id("alpha"), idempotencyKey="remove-alpha")
        return RecapDraft("cannot post")

    host = _host(boot.app, generate)
    try:
        host.observe(_turn(boot.address("alpha"), group, "during-removal"))
        assert host.wait_idle()
        assert called == [boot.address("alpha")]
        members = boot.call("conversations.get", conversationId=group)["members"]
        assert boot.agent_id("alpha") not in {row["memberId"] for row in members}
        assert len(messages(boot, group)) == 1
    finally:
        assert host.close()
