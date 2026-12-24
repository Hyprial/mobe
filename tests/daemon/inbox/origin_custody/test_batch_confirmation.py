"""Batch confirmation and origin claims follow the prepared response."""

import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.domain.messaging.inbox import InboxService
from mobe.core.domain.messaging.inbox.actor.errors import InboxAuthorityUnavailable
from mobe.core.domain.messaging.inbox.batch import contract as batch_contract
from mobe.core.domain.messaging.inbox.batch import render as batch_render
from mobe.core.domain.messaging.inbox.batch import service as batch
from mobe.core.domain.messaging.inbox.contracts.origin import OriginClaimant
from mobe.core.runtime.ports import StorageError, published_message_origin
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


@pytest.mark.parametrize("minimal", [False, True], ids=["full", "minimal"])
def test_confirmation_uses_live_members_of_prepared_batch(inbox, monkeypatch, caplog, minimal):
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
    header = batch_render._item_header
    intervened = False
    headless = OriginClaimant.headless(ACTOR)

    def display(item, index, total):
        if item.message_id == "kept":
            raise RuntimeError("display test")
        return header(item, index, total)

    def change_members(snapshot, **kwargs):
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
        return render(snapshot, **kwargs)

    monkeypatch.setattr(batch, "render_full", change_members)
    if minimal:
        monkeypatch.setattr(batch_render, "_item_header", display)
    view = batch.capture_batch(
        inbox, ACTOR, keys=(ACTOR,), origin_claim=OriginClaimant.principal()
    )

    assert view.message_ids == ("kept",)
    assert ("Content cannot be displayed." in view.text) is minimal
    assert sum(record.name == batch_render.__name__ for record in caplog.records) == int(minimal)
    if minimal:
        replay = batch.capture_batch(
            inbox, ACTOR, keys=(ACTOR,), cursor_token=view.cursor,
            origin_claim=OriginClaimant.principal(),
        )
        assert replay.cursor == view.cursor
        assert replay.text == view.text
        monkeypatch.setattr(batch_render, "_item_header", header)
        replay = batch.capture_batch(
            inbox, ACTOR, keys=(ACTOR,), cursor_token=view.cursor,
            origin_claim=OriginClaimant.principal(),
        )
        assert replay.cursor == view.cursor
        assert "Content cannot be displayed." not in replay.text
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


def test_display_keeps_the_batch_cursor(inbox, tmp_path, monkeypatch):
    names = tuple(f"message-{index:05d}" for index in range(64))
    for name in names:
        assert inbox.receive(make_message(name, ACTOR)).accepted
    options = {"keys": (ACTOR,), "actor_home": tmp_path, "limit_bytes": 1024}
    ordinary = batch.capture_batch(inbox, ACTOR, mark_fetched=False, **options)

    def display(*_args):
        raise ValueError("display test")

    monkeypatch.setattr(batch_render, "_item_header", display)
    prepared = batch.capture_batch(inbox, ACTOR, **options)

    assert prepared.cursor == ordinary.cursor
    assert prepared.message_ids == ordinary.message_ids == names
    assert prepared.text.count("Content cannot be displayed.") == len(names)
    assert all(inbox.has_fetched(name) for name in names)


@pytest.mark.parametrize("stage", ["origin", "group", "class"])
def test_batch_prepares_display_fields_per_member(inbox, monkeypatch, stage):
    for name, sender in (("first", "agent:op:node-1:v"), ("human", "user:op"), ("last", "agent:op:node-1:v")):
        assert inbox.receive(replace(make_message(name, ACTOR, body=name), sender=sender)).accepted
    options = {"keys": (ACTOR,)}
    with monkeypatch.context() as fault:
        if stage == "origin":
            def resolve(payload, sender):
                if sender == "user:op":
                    raise RecursionError("display test")
                return published_message_origin(payload, sender)

            options["_origin_resolver_for_test"] = resolve
        else:
            name = "_group_followup" if stage == "group" else "_classify"
            original = getattr(batch_contract, name)

            def field(row, **kwargs):
                if row.message.message_id == "human":
                    raise MemoryError("display test")
                return original(row, **kwargs)

            fault.setattr(batch_contract, name, field)
        prepared = batch.capture_batch(inbox, ACTOR, **options)

    expected = ("human", "first", "last") if stage == "origin" else ("first", "last", "human")
    assert prepared.message_ids == expected
    assert prepared.text.count("Content cannot be displayed.") == 1
    assert 'harness_read_body("human")' in prepared.text
    assert "body:\nfirst" in prepared.text
    assert "body:\nlast" in prepared.text
    assert all(inbox.has_fetched(name) for name in expected)
    replay = batch.capture_batch(inbox, ACTOR, keys=(ACTOR,), cursor_token=prepared.cursor)
    assert replay.cursor == prepared.cursor
    assert replay.message_ids == expected
    assert "body:\nhuman" in replay.text
    for name in expected:
        assert inbox.ack(ACTOR, name).acknowledged


@pytest.mark.parametrize("error", [sqlite3.OperationalError, OSError, InboxAuthorityUnavailable, StorageError])
def test_batch_origin_preserves_store_errors(inbox, error):
    assert inbox.receive(make_message("pending", ACTOR)).accepted

    def resolve(_payload, _sender):
        raise error("store test")

    with pytest.raises(error, match="store test"):
        batch.capture_batch(inbox, ACTOR, keys=(ACTOR,), _origin_resolver_for_test=resolve)
    assert not inbox.has_fetched("pending")
