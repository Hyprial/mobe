"""A send to a member that is not its cell's entry is refused (#2484).

The daemon reads the agent's inbox and the entry member's inbox only, so a
message to any other member used to be accepted and never handled.

The member is launched in every test here: an address nothing on this node
claims is refused earlier, for another reason.  The entry is unknown until a
test publishes one: creating an agent composes the real cell registry, whose
timing must not decide a test, so a stand-in replaces it until the app closes.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.actor.contracts import CellActorState
from mobe.core.domain.cells.actor.snapshot import CellActorSnapshot
from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, canonical_agent_uri, member_actor_uri
from tests.daemon.routing.failloud.conftest import OWNER, name_uri, send

MEMBER = name_uri(member_actor_uri("worker", "w1"))


@pytest.fixture
def flipped(flipped):
    flipped.desired_state.upsert_harness(
        HarnessLaunchSpec(harness="pi", name="worker", member="w1", headless=True)
    )
    assert flipped._local_recipient_claimed(MEMBER) is True
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            flipped, "_cell_actor_registry", SimpleNamespace(snapshot=lambda _cell_id: None), raising=False
        )
        yield flipped


def _publish_entry(app, entry: str) -> None:
    agent = app.agents.require("worker")
    current = CellActorSnapshot(
        cell_id=agent.cell_id, epoch="epoch", revision=1, effective_revision=1,
        state=CellActorState.ACTIVE, entry_member=entry,
    )
    app._cell_actor_registry.snapshot = lambda cell_id: current if cell_id == agent.cell_id else None


def _send(app, **fields) -> dict:
    return app.handle("message.send", {
        "from": app.agents.require("driver").uri, "to": [MEMBER], "summary": "hi", "message": "hi", **fields,
    })


@pytest.mark.parametrize("entry", ["own", "w2"])
def test_a_member_that_is_not_the_entry_is_refused_with_the_way_out(flipped, entry) -> None:
    worker = flipped.agents.require("worker")
    _publish_entry(flipped, worker.uri if entry == "own" else entry)

    with pytest.raises(DaemonRequestError) as refused:
        send(flipped, MEMBER)

    assert (refused.value.code, refused.value.data) == ("UNSUPPORTED_TARGET", {"target": MEMBER})
    assert worker.uri in str(refused.value) and "entry member" in str(refused.value)
    assert flipped._inbox.outbox_count() == 0
    assert not flipped._inbox.pending_messages(MEMBER)


def test_a_retried_send_keeps_its_first_answer(flipped, owned_inbox) -> None:
    (first,) = _send(flipped, idempotencyKey="before-the-entry-was-known")["deliveries"]
    assert first["accepted"] is True
    _publish_entry(flipped, flipped.agents.require("worker").uri)

    with pytest.raises(DaemonRequestError) as refused:
        _send(flipped, idempotencyKey="a-new-send")
    (again,) = _send(flipped, idempotencyKey="before-the-entry-was-known")["deliveries"]

    assert refused.value.code == "UNSUPPORTED_TARGET"
    assert {key: again[key] for key in ("target", "messageId", "accepted")} == {
        "target": MEMBER, "messageId": first["messageId"], "accepted": True,
    }


def test_the_entry_member_and_the_agent_still_receive(flipped) -> None:
    worker = flipped.agents.require("worker")
    _publish_entry(flipped, "w1")

    for target in (MEMBER, worker.uri):
        (delivery,) = send(flipped, target)["deliveries"]
        assert (delivery["target"], delivery["accepted"]) == (target, True)


def test_an_unknown_entry_refuses_nothing(flipped) -> None:
    (delivery,) = send(flipped, MEMBER)["deliveries"]

    assert delivery["accepted"] is True


def test_a_member_on_another_device_is_left_to_that_device(flipped) -> None:
    _publish_entry(flipped, flipped.agents.require("worker").uri)
    remote = canonical_agent_uri(OWNER, "far-node", member_actor_uri("worker", "w1"))

    (delivery,) = send(flipped, remote)["deliveries"]

    assert (delivery["target"], delivery["accepted"]) == (remote, True)


def _ask_from_member(app) -> str:
    driver = app.agents.require("driver").uri
    asked = InboxMessage(
        message_id="m-asked", conversation_id="c-asked", sender=MEMBER, recipient=driver,
        payload=b'{"message":"question"}', intent="request", lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        idempotency_key="m-asked", created_at_ms=1,
    )
    assert app._inbox.receive(asked).accepted
    return driver


def test_an_answer_to_the_member_is_not_refused(flipped) -> None:
    _publish_entry(flipped, flipped.agents.require("worker").uri)
    driver = _ask_from_member(flipped)

    answered = flipped.handle("message.reply", {
        "from": driver, "messageId": "m-asked", "summary": "hi", "message": "answer",
    })

    assert answered["replied"] is True


def test_a_send_that_answers_the_member_is_not_refused(flipped) -> None:
    _publish_entry(flipped, flipped.agents.require("worker").uri)
    _ask_from_member(flipped)

    (delivery,) = _send(flipped, replyTo="m-asked")["deliveries"]

    assert (delivery["target"], delivery["accepted"]) == (MEMBER, True)


def test_a_session_plugin_post_to_the_member_is_not_refused(flipped) -> None:
    _publish_entry(flipped, flipped.agents.require("worker").uri)

    posted = flipped.submit_message("message.send", {
        "from": flipped.agents.require("driver").uri, "to": [MEMBER], "summary": "hi", "message": "hi",
        "idempotencyKey": "block-1",
    }, "daemon", recorded_message_id="block-1")

    assert posted["messageId"] == "block-1"
    assert posted["deliveries"][0]["accepted"] is True
