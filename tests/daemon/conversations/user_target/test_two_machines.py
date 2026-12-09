"""Two isolated homes must agree on the conversation and honor their own recipient binding."""

import pytest

from mobe.core.app.composition.conversations import compose_conversation_recorder
from mobe.kernel import DaemonRequestError, canonical_agent_uri, ipc_errors
from tests.daemon.acceptance.acceptance_support import attach_cell_orgfs
from tests.daemon.conversations.bypass.bypass_support import stored
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET, bound_sender as bound_sender, user_agent_id_address,
)
from tests.support.golden.app import ALPHA, OWNER, OWNER_USER, SESSIONS, golden_daemon as golden_daemon

SECOND_ALPHA = canonical_agent_uri(OWNER, "node-2", "alpha")
LEGACY_CONVERSATION = "dc.274nyuw5e3t2r2mjhevbzyqpse"
UID_CONVERSATION = "dc.xxivgiv5cp3erx6hpp555mvvwa"
PUBLIC_RECIPIENT = BOUND_TARGET


@pytest.fixture
def homes(golden_daemon, monkeypatch, retained):
    apps = []
    for node in ("node-1", "node-2"):
        daemon = golden_daemon(user_agent=retained, bound_owner=True, links=False, node=node)
        attach_cell_orgfs(daemon.app, monkeypatch)
        assert compose_conversation_recorder(daemon.app, start=False, clock_ms=daemon.clock.ms)
        apps.append(daemon.app)
    first, second = apps
    assert (first.node_id, second.node_id) == ("node-1", "node-2")
    assert first.mobe_home != second.mobe_home
    return first, second


def _send(app, sender, target, key, bound_sender):
    params = {"from": sender, "summary": "s", "message": f"body {key}", "idempotencyKey": key}
    if sender not in (OWNER_USER, BOUND_TARGET):
        params["sessionRef"] = SESSIONS["alpha"]
    if target == BOUND_TARGET:
        return bound_sender(app, params)
    return app.handle("message.send", {**params, "to": [target]}, _trusted_message_origin="ipc")


@pytest.mark.parametrize("retained", [True, False], ids=["retained-agent", "clean-home"])
@pytest.mark.parametrize(("target", "conversation"), [(OWNER_USER, LEGACY_CONVERSATION), (BOUND_TARGET, UID_CONVERSATION)])
def test_both_machines_derive_the_same_owner_conversation(homes, bound_sender, target, conversation, retained):
    first, second = homes
    if target == OWNER_USER and (not retained or PUBLIC_RECIPIENT != OWNER_USER):
        for app, sender in [(first, ALPHA), (second, SECOND_ALPHA)]:
            with pytest.raises(DaemonRequestError) as refused:
                _send(app, sender, target, "agent-to-owner", bound_sender)
            assert refused.value.code == ipc_errors.TARGET_UNRESOLVED
            assert not app._inbox.pending_messages(BOUND_TARGET)
        return
    inbound = _send(first, ALPHA, target, "agent-to-owner", bound_sender)
    outbound = _send(second, target, ALPHA, "owner-to-agent", bound_sender)
    assert inbound["conversationId"] == outbound["conversationId"] == conversation
    assert _send(first, ALPHA, target, "agent-to-owner", bound_sender)["deliveries"] == inbound["deliveries"]
    assert stored(first, inbound["messageId"])["inbox"]["recipient"] == target
    assert stored(second, inbound["messageId"]) == {}


@pytest.mark.parametrize(("address", "retained"), [("remote-name", False), ("remote-name", True), ("own-id", True)])
def test_installed_agent_addresses_on_each_home(homes, bound_sender, address, retained):
    first, second = homes
    for app, peer, sender in [(first, second, ALPHA), (second, first, SECOND_ALPHA)]:
        target = (f"agent:{OWNER}:{peer.node_id}:mobe-user" if address == "remote-name"
                  else user_agent_id_address(app))
        if not retained or PUBLIC_RECIPIENT != OWNER_USER:
            with pytest.raises(DaemonRequestError) as refused:
                _send(app, sender, target, address, bound_sender)
            assert refused.value.code == ipc_errors.TARGET_UNRESOLVED
            assert not app._inbox.pending_messages(BOUND_TARGET)
            continue
        direct = _send(app, sender, OWNER_USER, "direct", bound_sender)
        answer = _send(app, sender, target, address, bound_sender)
        assert answer["deliveries"][0]["target"] == OWNER_USER
        assert answer["conversationId"] == direct["conversationId"]
        if app is first:
            assert answer["conversationId"] == LEGACY_CONVERSATION
        assert stored(app, answer["messageId"])["inbox"]["recipient"] == OWNER_USER
