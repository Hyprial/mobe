"""Window sessions of the desktop page: admission, end, ownership."""

from __future__ import annotations

import threading

import pytest

from mobe.core.edge.api.ipc.page import PageSessions
from mobe.core.edge.api.ipc.page.sessions import MAX_KNOWN_WINDOWS
from mobe.kernel import DaemonRequestError


def _open(table: PageSessions, window: str = "w1", **changes):
    return table.open({"compat": 1, "appVersion": "1.0", "window": window, **changes}, daemon_version="2.0")


def _refused(call) -> DaemonRequestError:
    with pytest.raises(DaemonRequestError) as caught:
        call()
    return caught.value


@pytest.mark.parametrize(("compat", "update"), [(2, "daemon"), (99, "daemon")])
def test_another_compat_number_gets_no_session(compat: int, update: str) -> None:
    table = PageSessions()
    error = _refused(lambda: _open(table, compat=compat, somethingNew=True))
    assert (error.code, error.data) == (
        "PAGE_INCOMPATIBLE", {"compat": 1, "daemonVersion": "2.0", "update": update})
    assert len(table) == 0


def test_an_older_page_is_told_to_update_the_app(monkeypatch) -> None:
    monkeypatch.setattr("mobe.core.edge.api.ipc.page.sessions.PAGE_COMPAT", 2)
    assert _refused(lambda: _open(PageSessions())).data["update"] == "app"


@pytest.mark.parametrize("changes", [
    {"compat": True}, {"compat": "1"}, {"compat": 0}, {"window": ""}, {"window": 3}, {"window": "w" * 257}, {"owner": "x"},
])
def test_a_malformed_handshake_is_refused(changes: dict) -> None:
    table = PageSessions()
    assert _refused(lambda: _open(table, **changes)).code == "INVALID_ARGUMENT"
    assert len(table) == 0


def test_the_limit_refuses_a_new_window_and_keeps_the_open_ones() -> None:
    table = PageSessions(capacity=2)
    first, second = _open(table, "a"), _open(table, "b")
    assert _refused(lambda: _open(table, "c")).code == "PAGE_SESSION_LIMIT"
    assert not first.ended.is_set() and not second.ended.is_set()
    again = _open(table, "a")
    assert first.ended.is_set() and not again.ended.is_set()
    table.end(second)
    _open(table, "c")


def test_a_late_end_of_a_replaced_session_leaves_the_new_one_open() -> None:
    table = PageSessions()
    old = _open(table)
    new = _open(table)
    table.end(old)
    with table.call(new.id) as session:
        assert session is new


def test_an_ended_session_refuses_new_calls_and_lets_an_admitted_one_finish() -> None:
    table = PageSessions()
    session = _open(table)
    with table.call(session.id):
        table.end(session)
        assert session.ended.is_set()
        assert _refused(lambda: table.call(session.id).__enter__()).code == "PAGE_SESSION_ENDED"
        assert table.drain(session, 0.01) is False
    assert table.drain(session, 0) is True
    for unknown in ("nobody", None, 3):
        assert _refused(lambda: table.call(unknown).__enter__()).code == "PAGE_SESSION_ENDED"


def test_the_drain_ends_when_the_last_reply_was_written() -> None:
    table = PageSessions()
    session = _open(table)
    call = table.call(session.id)
    call.__enter__()
    table.end(session)
    drained: list[bool] = []
    waiter = threading.Thread(target=lambda: drained.append(table.drain(session, 10)))
    waiter.start()
    call.__exit__(None, None, None)
    waiter.join(5)
    assert drained == [True]


def test_a_window_keeps_what_it_started_across_handshakes_and_shares_it_with_nobody() -> None:
    table = PageSessions()
    first, other = _open(table, "a"), _open(table, "b")
    table.started(first, "login-1")
    table.end(first)
    table.end(other)
    again, other = _open(table, "a"), _open(table, "b")
    assert table.owns(again, "login-1") and not table.owns(other, "login-1")
    assert not table.owns(again, None) and not table.owns(again, "login-2")


def test_closed_windows_are_forgotten_and_open_ones_are_not() -> None:
    table = PageSessions()
    kept = _open(table, "kept")
    table.started(kept, "op")
    for number in range(MAX_KNOWN_WINDOWS + 5):
        table.end(_open(table, f"w{number}"))
    assert table.owns(kept, "op") and len(table._operations) <= MAX_KNOWN_WINDOWS


def test_a_late_answer_does_not_grow_the_list_of_known_windows() -> None:
    table = PageSessions()
    late = _open(table, "late")
    table.end(late)
    for number in range(MAX_KNOWN_WINDOWS):
        table.end(_open(table, f"w{number}"))
    table.started(late, "op")
    assert table.owns(late, "op") and len(table._operations) == MAX_KNOWN_WINDOWS
