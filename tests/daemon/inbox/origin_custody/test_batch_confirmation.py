"""Batch confirmation and origin claims follow the prepared response."""

from pathlib import Path

import pytest

from mobe.core.domain.messaging.inbox import InboxService
from mobe.core.domain.messaging.inbox.actor.errors import InboxAuthorityUnavailable
from mobe.core.domain.messaging.inbox.batch import service as batch
from mobe.core.domain.messaging.inbox.contracts.origin import OriginClaimant
from .support import make_message
from .test_origin_claims_core import _new_facade


ACTOR = "agent:op:node-1:w"


@pytest.fixture
def inbox(tmp_path):
    facade, host = _new_facade(tmp_path, session_current=lambda actor, ref: True)
    try:
        yield facade
    finally:
        facade.close()
        host.shutdown()


@pytest.mark.parametrize(
    "claimant",
    [OriginClaimant.headless(ACTOR), OriginClaimant.session(ACTOR, "ref")],
    ids=["headless", "session"],
)
@pytest.mark.parametrize("stage", ["render", "confirm"])
def test_claims_follow_prepared_batch(inbox, tmp_path, monkeypatch, claimant, stage):
    assert inbox.receive(make_message("earlier", ACTOR)).accepted
    earlier = batch.capture_batch(inbox, ACTOR, keys=(ACTOR,), origin_claim=claimant)
    assert earlier.message_ids == ("earlier",)
    original_claim = inbox.read_origin_claims()["earlier"]
    assert inbox.receive(make_message("next", ACTOR, body="b" * 3000)).accepted
    original_snapshot = inbox.batch_snapshot

    def confirm(*args, **kwargs):
        if kwargs.get("mark_fetched") and kwargs.get("cursor") is not None:
            assert list((tmp_path / "state" / "inbox-batches").glob("*.md"))
            raise RuntimeError("confirmation test")
        return original_snapshot(*args, **kwargs)

    def render(*args, **kwargs):
        assert not inbox.has_fetched("next")
        raise RuntimeError("render test")

    with monkeypatch.context() as fault:
        if stage == "confirm":
            fault.setattr(inbox, "batch_snapshot", confirm)
        else:
            fault.setattr(batch, "render_full", render)
        with pytest.raises(
            RuntimeError, match=f"{stage if stage == 'render' else 'confirmation'} test"
        ):
            batch.capture_batch(
                inbox,
                ACTOR,
                keys=(ACTOR,),
                origin_claim=claimant,
                limit_bytes=1024,
                actor_home=tmp_path,
            )

    assert inbox.read_origin_claims() == {"earlier": original_claim}
    assert not inbox.has_fetched("next")
    view = batch.capture_batch(
        inbox,
        ACTOR,
        keys=(ACTOR,),
        origin_claim=claimant,
        limit_bytes=1024,
        actor_home=tmp_path,
    )
    assert view.message_ids == ("earlier", "next")
    assert inbox.has_fetched("next")
    assert inbox.read_origin_claims()["next"].owner_kind == claimant.owner_kind


def test_confirmation_uses_live_members_of_prepared_batch(inbox, monkeypatch):
    now = 100
    monkeypatch.setattr(InboxService, "_now_ms", staticmethod(lambda: now))
    for message in (
        make_message("settled", ACTOR, created_at_ms=10),
        make_message("due", ACTOR, created_at_ms=11, expires_at_ms=110),
        make_message("kept", ACTOR, created_at_ms=12),
        make_message("claimed", ACTOR, created_at_ms=13),
    ):
        assert inbox.receive(message).accepted
    render = batch.render_full
    intervened = False
    headless = OriginClaimant.headless(ACTOR)

    def change_members(snapshot):
        nonlocal intervened, now
        if not intervened:
            intervened = True
            assert [i.message_id for i in snapshot.items] == [
                "settled",
                "due",
                "kept",
                "claimed",
            ]
            assert inbox.ack(ACTOR, "settled").acknowledged
            now = 111
            assert inbox.claim_origin(ACTOR, ("claimed",), headless).claimed_ids == (
                "claimed",
            )
            assert inbox.receive(
                make_message("later", ACTOR, created_at_ms=111)
            ).accepted
        return render(snapshot)

    monkeypatch.setattr(batch, "render_full", change_members)
    view = batch.capture_batch(
        inbox, ACTOR, keys=(ACTOR,), origin_claim=OriginClaimant.principal()
    )

    assert view.message_ids == ("kept",)
    assert inbox.has_fetched("kept")
    assert not inbox.has_fetched("due")
    assert not inbox.has_fetched("claimed")
    assert not inbox.has_fetched("later")
    competing = batch.capture_batch(
        inbox, ACTOR, keys=(ACTOR,), origin_claim=headless, only=("claimed",)
    )
    assert competing.message_ids == ("claimed",)
    assert inbox.has_fetched("claimed")
    after = batch.capture_batch(
        inbox,
        ACTOR,
        keys=(ACTOR,),
        after_token=view.cursor,
        origin_claim=OriginClaimant.principal(),
    )
    assert after.message_ids == ("later",)


def test_batch_can_be_prepared_after_storage_reopens(tmp_path, monkeypatch):
    facade, host = _new_facade(tmp_path)
    closed = False
    try:
        assert facade.receive(make_message("pending", ACTOR, body="b" * 3000)).accepted
        render = batch._render_enriched_response

        def close_after_prepare(*args, **kwargs):
            nonlocal closed
            prepared = render(*args, **kwargs)
            assert Path(prepared["delivery"]["spillPath"]).is_file()
            assert not facade.has_fetched("pending")
            facade.close()
            closed = True
            return prepared

        with monkeypatch.context() as fault:
            fault.setattr(batch, "_render_enriched_response", close_after_prepare)
            with pytest.raises(InboxAuthorityUnavailable, match="closing"):
                batch.capture_batch(
                    facade, ACTOR, keys=(ACTOR,), actor_home=tmp_path, limit_bytes=1024
                )
    finally:
        if not closed:
            facade.close()
        host.shutdown()

    reopened, host = _new_facade(tmp_path)
    try:
        assert not reopened.has_fetched("pending")
        view = batch.capture_batch(
            reopened, ACTOR, keys=(ACTOR,), actor_home=tmp_path, limit_bytes=1024
        )
        assert view.message_ids == ("pending",)
        assert reopened.has_fetched("pending")
    finally:
        reopened.close()
        host.shutdown()
