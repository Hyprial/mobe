"""An external reminder and a native batch compete for the same inbox row."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.terminals.members import has_unread
from mobe.core.domain.messaging.inbox.actor.errors import InboxAuthorityUnavailable
from mobe.core.domain.messaging.inbox.batch.service import capture_batch
from tests.daemon.inbox.authority.full_writer.support import _message
from .test_member_deliveries import ACTOR, race, reserve
from .test_member_turns import opened


def attempt(operation="op2"):
    from mobe.core.domain.messaging.inbox.contracts.ports import HostAttempt

    return HostAttempt("target", "binding", "caller", operation)


def claim(facade, message="d2", *, host=None, expected=0):
    return facade.reserve_member_delivery(
        ACTOR, "m", "external", message, (message,),
        host=host or attempt(), expected_attempt=expected,
    )["reserved"]


def confirm(facade, host, receipt="accepted", number=1):
    return facade.confirm_member_delivery(
        ACTOR, "m", "external", "d2", number, receipt, host=host,
    )


@pytest.mark.parametrize("confirmed", [False, True])
def test_native_recovery_never_sweeps_an_external_attempt_into_new_work(tmp_path, confirmed):
    database = tmp_path / "inbox.sqlite3"
    with opened(database) as facade:
        assert facade.receive(_message("d2")).accepted
        assert claim(facade)
        if confirmed:
            assert confirm(facade, attempt())
    with opened(database) as facade:
        app = SimpleNamespace(agents={})
        assert facade.has_pending_work(ACTOR)
        for taken in (False, True):
            assert not has_unread(app, facade, ACTOR, taken=taken)
        assert facade.receive(_message("d3")).accepted
        for taken in (False, True):
            assert has_unread(app, facade, ACTOR, taken=taken)
        assert [m.message_id for m in facade.pending_messages(ACTOR)] == ["d2", "d3"]
        assert not reserve(facade, ("d2",), launch="native")["reserved"]
        assert not claim(facade, host=attempt("other"))
        assert [m.message_id for m in facade.dispatchable_messages(ACTOR)] == ["d3"]
        assert [m.message_id for m in facade.admitted_dispatchable(ACTOR)] == ["d3"]
        assert [m.message_id for m in facade.admitted_pending(ACTOR)] == ["d3"]
        batch = capture_batch(facade, ACTOR, keys=(ACTOR,))
        assert [row.message_id for row in batch.items] == ["d3"]
        assert reserve(facade, ("d3",), launch="native", batch_cursor=batch.cursor)["reserved"]
        assert not reserve(facade, ("d3",), launch="native", batch_cursor=batch.cursor)["reserved"]
        assert [m.message_id for m in facade.fetch_pending(ACTOR)] == ["d3"]
        assert not facade.has_fetched("d2")
        assert facade.member_delivery(ACTOR, "m", "d2")["state"] == ("confirmed" if confirmed else "unknown")
        assert facade.host_attempt(ACTOR, "m", "d2").host == attempt()
        assert facade.host_attempt(ACTOR, "other", "d2") is None
        assert facade.host_attempt(ACTOR, "m", "d3") is None


def test_confirmation_bound_to_original_attempt_and_not_a_native_turn(tmp_path):
    with opened(tmp_path / "inbox.sqlite3") as facade:
        assert facade.receive(_message("d2")).accepted
        host = attempt()
        assert sum(race(lambda: claim(facade))) == 1
        assert not facade.confirm_member_delivery(ACTOR, "m", "external", "d2", 1, "native")
        for field in ("target", "binding", "caller", "operation"):
            assert not confirm(facade, replace(host, **{field: "other"}))
        assert confirm(facade, host) and confirm(facade, host)
        assert not confirm(facade, host, "other")
        record = facade.host_attempt(ACTOR, "m", "d2")
        assert (record.host, record.receipt, record.attempt, record.launch_id) == (host, "accepted", 1, "external")
        assert facade.member_delivery(ACTOR, "m", "d2")["turnId"] is None
        assert not facade.turn_routes(ACTOR, "d2", turn_id=None, member="m")
        assert not facade.has_fetched("d2")
        assert facade.next(ACTOR).message_id == "d2"


def test_a_retry_grant_cannot_move_to_another_binding_or_a_native_terminal(tmp_path):
    with opened(tmp_path / "inbox.sqlite3") as facade:
        assert facade.receive(_message("d2")).accepted
        assert claim(facade)
        assert facade.retry_member_delivery(ACTOR, "m", "d2", 1)["authorized"]
        assert not reserve(facade, ("d2",), launch="native", expected_attempt=1)["reserved"]
        assert not claim(facade, expected=1)
        for field in ("target", "binding"):
            assert not claim(facade, expected=1, host=replace(attempt("op3"), **{field: "other"}))
        assert sum(race(lambda: claim(facade, expected=1, host=attempt("op3")))) == 1
        assert not confirm(facade, attempt())
        assert confirm(facade, attempt("op3"), number=2)


def test_late_proof_cancels_an_unused_retry_permit(tmp_path):
    with opened(tmp_path / "inbox.sqlite3") as facade:
        assert facade.receive(_message("d2")).accepted
        assert claim(facade)
        assert facade.retry_member_delivery(ACTOR, "m", "d2", 1)["authorized"]
        assert confirm(facade, attempt())
        assert not claim(facade, expected=1, host=attempt("op3"))


def test_only_single_unfetched_live_deliveries_can_be_reserved(tmp_path):
    with opened(tmp_path / "inbox.sqlite3") as facade:
        assert not claim(facade)
        assert facade.receive(_message("d2")).accepted
        assert facade.receive(_message("d3")).accepted
        assert not claim(facade, host=attempt(""))
        assert claim(facade)
        assert not claim(facade, "d3")
        assert not facade.member_delivery(ACTOR, "m", "d3")
        assert facade.fetch_pending(ACTOR)
        assert not claim(facade, "d3", host=attempt("op3"))
        assert facade.receive_system_notice(_message("n", intent="system"))
        assert not claim(facade, "n", host=attempt("op4"))
        assert facade.receive(_message("d4")).accepted
        assert facade.ack(ACTOR, "d4").acknowledged
        assert not claim(facade, "d4", host=attempt("op4"))


def test_reservation_and_host_metadata_roll_back_together(tmp_path):
    database = tmp_path / "inbox.sqlite3"
    with opened(database) as facade:
        assert facade.receive(_message("d2")).accepted
        with closing(sqlite3.connect(database)) as db:
            db.execute("""CREATE TRIGGER reject_op BEFORE INSERT ON member_host_attempts
                          BEGIN SELECT RAISE(ABORT,'cannot durably record operation'); END""")
            with pytest.raises(InboxAuthorityUnavailable):
                claim(facade)
            assert facade.member_deliveries(ACTOR) == []
            assert not facade.host_attempt(ACTOR, "m", "d2")


def test_native_cursor_is_checked_again_before_auto_fetch(tmp_path):
    with opened(tmp_path / "inbox.sqlite3") as facade:
        assert facade.receive(_message("d2")).accepted
        before = capture_batch(facade, ACTOR, keys=(ACTOR,), mark_fetched=False)
        assert [row.message_id for row in before.items] == ["d2"]
        assert claim(facade)
        replay = capture_batch(facade, ACTOR, keys=(ACTOR,), cursor_token=before.cursor)
        assert not replay.items
        assert not facade.has_fetched("d2")
        assert facade.receive(_message("d3")).accepted
        new = capture_batch(facade, ACTOR, keys=(ACTOR,), after_token=before.cursor)
        assert [row.message_id for row in new.items] == ["d3"]


def test_native_batch_owns_each_item_even_if_operation_never_returns(tmp_path):
    with opened(tmp_path / "inbox.sqlite3") as facade:
        for message in ("d2", "d3"):
            assert facade.receive(_message(message)).accepted
        batch = capture_batch(facade, ACTOR, keys=(ACTOR,), mark_fetched=False)
        assert not reserve(facade, ("d2", "d3"), batch_cursor=batch.cursor, host=attempt())["reserved"]
        assert reserve(facade, ("d2", "d3"), batch_cursor=batch.cursor)["reserved"]
        assert not claim(facade, "d3")
        assert not confirm(facade, attempt())
        assert facade.retry_member_delivery(ACTOR, "m", "d2", 1)["authorized"]
        assert not claim(facade, expected=1)
