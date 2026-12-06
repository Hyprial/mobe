"""A native start is uncertain from the inbox commit, not from a carrier journal."""

import multiprocessing
import os
import sqlite3
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest

from mobe.core.domain.messaging.inbox.actor.errors import InboxAuthorityUnavailable
from mobe.core.domain.messaging.inbox.batch.service import capture_batch
from tests.daemon.inbox.authority.full_writer.support import _message
from .test_member_turns import opened


ACTOR = _message("x").recipient


def reserve(facade, ids=("head",), launch="l1", member="m", **kwargs):
    return facade.reserve_member_delivery(ACTOR, member, launch, ids[0], ids, **kwargs)


def retry(facade, expected=1):
    return facade.retry_member_delivery(ACTOR, "m", "head", expected)


def record(facade):
    return facade.member_delivery(ACTOR, "m", "head")


def crash_writer(database, provider_accepted):
    with opened(database) as facade:
        assert facade.receive(_message("head")).accepted
        assert reserve(facade) == {"reserved": True, "attempt": 1}
        if provider_accepted:
            (database.parent / "provider-accepted").write_text("native-turn-1")
        os._exit(42)


@pytest.mark.parametrize(
    "provider_accepted", [False, True], ids=["before-send", "response-lost"]
)
def test_abrupt_exit_leaves_the_same_non_replayable_unknown(
    tmp_path, provider_accepted
):
    database = tmp_path / "inbox.sqlite3"
    child = multiprocessing.get_context("spawn").Process(
        target=crash_writer, args=(database, provider_accepted)
    )
    child.start()
    try:
        child.join(15)
        assert child.exitcode == 42
    finally:
        if child.is_alive():
            child.kill()
            child.join()
        child.close()
    assert (tmp_path / "provider-accepted").exists() is provider_accepted
    with opened(database) as recovered:
        assert record(recovered) == {
            "seq": 1,
            "actor": ACTOR,
            "member": "m",
            "launchId": "l1",
            "deliveryId": "head",
            "messageIds": ["head"],
            "batchCursor": None,
            "state": "unknown",
            "attempt": 1,
            "turnId": None,
        }
        assert not reserve(recovered, launch="replacement")["reserved"]
        assert recovered.member_deliveries(ACTOR, "m") == [record(recovered)]
        assert recovered.next(ACTOR).message_id == "head"


def race(call):
    barrier = Barrier(4)

    def run(_):
        barrier.wait(5)
        return call()

    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(run, range(4)))


def test_operator_and_reserve_replays_open_exactly_one_new_attempt(tmp_path):
    database = tmp_path / "inbox.sqlite3"
    with opened(database) as facade:
        assert facade.receive(_message("head")).accepted
        assert sum(x["reserved"] for x in race(lambda: reserve(facade))) == 1
        assert sum(x["authorized"] for x in race(lambda: retry(facade))) == 1
        assert record(facade)["state"] == "retry_authorized"
        assert record(facade)["attempt"] == 1
        assert not facade.confirm_member_delivery(ACTOR, "m", "l1", "head", 1, "old")
    with opened(database) as facade:
        assert not reserve(facade)["reserved"]
        assert not reserve(facade, member="other", expected_attempt=1)["reserved"]
        wins = race(lambda: reserve(facade, launch="replacement", expected_attempt=1))
        assert [x for x in wins if x["reserved"]] == [{"reserved": True, "attempt": 2}]
        assert retry(facade) == {"authorized": False, "reason": "attempt_mismatch"}
        for member, launch, attempt in [
            ("m", "l1", 1),
            ("m", "l1", 2),
            ("other", "replacement", 2),
        ]:
            assert not facade.confirm_member_delivery(
                ACTOR, member, launch, "head", attempt, "late"
            )
        assert facade.confirm_member_delivery(
            ACTOR, "m", "replacement", "head", 2, "native-2"
        )
        assert facade.confirm_member_delivery(
            ACTOR, "m", "replacement", "head", 2, "native-2"
        )
        assert not facade.confirm_member_delivery(
            ACTOR, "m", "replacement", "head", 2, "other-turn"
        )
        assert not retry(facade, 2)["authorized"]
    with opened(database) as facade:
        assert (record(facade)["state"], record(facade)["turnId"]) == (
            "confirmed",
            "native-2",
        )
        assert not reserve(facade)["reserved"]


def test_recovery_uses_original_batch_even_with_new_pending_rows_and_no_cache(tmp_path):
    database = tmp_path / "inbox.sqlite3"
    alias = "agent:owner:node-b:alias"
    keys = (ACTOR, alias)
    with opened(database) as facade:
        assert facade.receive(_message("head")).accepted
        assert facade.receive(replace(_message("alias"), recipient=alias)).accepted
        assert facade.receive_system_notice(_message("notice", intent="system"))
        batch = capture_batch(facade, ACTOR, keys=keys)
        ids = tuple(item.message_id for item in batch.items)
        assert set(ids) == {"head", "alias", "notice"}
        assert not reserve(facade, ids, batch_cursor=batch.cursor)["reserved"]
        assert not reserve(
            facade, tuple(reversed(ids)), recipient_keys=keys, batch_cursor=batch.cursor
        )["reserved"]
        assert reserve(facade, ids, recipient_keys=keys, batch_cursor=batch.cursor)[
            "reserved"
        ]
        assert not reserve(facade, (ids[-1],), member="second", recipient_keys=keys)[
            "reserved"
        ]
        assert facade.receive(_message("new")).accepted
    with opened(database) as recovered:
        original = recovered.member_deliveries(ACTOR, "m")[0]
        assert original["messageIds"] == list(ids)
        replay = capture_batch(
            recovered,
            ACTOR,
            keys=keys,
            cursor_token=original["batchCursor"],
            epoch="new",
        )
        assert tuple(x.message_id for x in replay.items) == ids
        assert recovered.retry_member_delivery(ACTOR, "m", ids[0], 1)["authorized"]
        assert reserve(
            recovered,
            ids,
            recipient_keys=keys,
            batch_cursor=batch.cursor,
            expected_attempt=1,
        )["reserved"]
        assert recovered.ack(alias, "alias").acknowledged
        assert recovered.retry_member_delivery(ACTOR, "m", ids[0], 2) == {
            "authorized": False,
            "reason": "not_pending",
        }


def test_failed_batch_write_rolls_back_the_permit_and_every_item(tmp_path):
    database = tmp_path / "inbox.sqlite3"
    with opened(database) as facade:
        for message_id in ("head", "next"):
            assert facade.receive(_message(message_id)).accepted
        batch = capture_batch(facade, ACTOR, keys=(ACTOR,))
        ids = tuple(item.message_id for item in batch.items)
        with closing(sqlite3.connect(database)) as db:
            db.execute("""CREATE TRIGGER reject_second BEFORE INSERT ON member_delivery_items
                          WHEN NEW.position=1 BEGIN SELECT RAISE(ABORT,'reject second'); END""")
        with pytest.raises(InboxAuthorityUnavailable):
            reserve(facade, ids, batch_cursor=batch.cursor)
        assert facade.member_deliveries(ACTOR) == []
    with opened(database) as recovered:
        assert reserve(recovered, ids=(ids[0],))["reserved"]


def test_scope_live_rows_and_keyset_paging(tmp_path):
    with opened(tmp_path / "inbox.sqlite3") as facade:
        assert not reserve(facade)["reserved"]
        assert facade.receive(_message("head")).accepted
        assert facade.receive(_message("expired"), now_ms=10).accepted
        assert not reserve(facade, ("expired",))["reserved"]
        assert not facade.reserve_member_delivery(
            "other", "m", "l1", "head", ("head",)
        )["reserved"]
        assert not facade.reserve_member_delivery(
            ACTOR, "m", "l1", "forged", ("head",)
        )["reserved"]
        assert not reserve(facade, ("head", "nonexistent"))["reserved"]
        assert reserve(facade)["reserved"]
        assert facade.receive(_message("next")).accepted
        assert reserve(facade, ("next",), member="other")["reserved"]
        (first,) = facade.member_deliveries(ACTOR, limit=1)
        (second,) = facade.member_deliveries(ACTOR, after=first["seq"], limit=1)
        assert (first["deliveryId"], second["deliveryId"]) == ("head", "next")
        assert not facade.member_deliveries("foreign")
        assert facade.member_delivery(ACTOR, "other", "head") is None
        assert facade.retry_member_delivery(ACTOR, "other", "head", 1) == {
            "authorized": False,
            "reason": "not_found",
        }
        assert retry(facade)["authorized"]
        assert facade.ack(ACTOR, "head").acknowledged
        assert not reserve(facade, expected_attempt=1)["reserved"]
