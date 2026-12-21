"""The node announces its spaces once per change window (#1808, O1)."""

from __future__ import annotations

from pathlib import Path
import threading

from mobe.core.edge.adapters.storage.replicated_spaces.composition.binding import AnnounceWindow
from mobe.core.edge.adapters.transport.transport import KeySpace, TransportSample

from .support import ManualTimers, Node, seed


def test_binding_a_hundred_spaces_announces_them_once(tmp_path: Path) -> None:
    spaces = seed(tmp_path, 100)
    node = Node(tmp_path)
    try:
        node.bind()
        assert node.native.announces == [sorted(spaces)]
    finally:
        node.close()


def test_ten_creations_in_one_window_announce_twice_and_the_last_names_all(tmp_path: Path) -> None:
    node = Node(tmp_path)
    try:
        node.bind()
        request, requested = node.runtime._request_announce, threading.Semaphore(0)  # noqa: SLF001 - a space is bound first

        def counted(**options: bool) -> None:
            request(**options)
            requested.release()

        node.runtime._request_announce = counted  # noqa: SLF001
        spaces = [node.create(f"space-{index}") for index in range(10)]
        for space_id in spaces:
            assert node.runtime._mesh(space_id) is not None  # noqa: SLF001 - what the first use does
        assert all(requested.acquire(timeout=10) for _ in spaces)
        assert len(node.native.announces) == 1
        node.timers.fire()
        assert len(node.native.announces) == 2
        assert node.native.announces[-1] == sorted(spaces)
        node.timers.fire()
        assert len(node.native.announces) == 2
    finally:
        node.close()


def test_close_withdraws_last_and_a_late_timer_sends_nothing(tmp_path: Path) -> None:
    seed(tmp_path, 1)
    node = Node(tmp_path)
    node.bind()
    node.runtime._request_announce()  # noqa: SLF001 - any later change
    late = list(node.timers.armed.values())
    node.close()
    for generation, _delay, callback in late:
        callback(generation)
    assert node.native.announces[-1] == []


def test_a_window_is_not_extended_by_further_changes() -> None:
    timers = ManualTimers()
    sent: list[int] = []
    window = AnnounceWindow(lambda: not sent.append(1), timers)
    for _ in range(50):
        window.note_change()
    assert (len(sent), timers.arms) == (1, 1)
    timers.fire()
    assert (len(sent), timers.arms) == (2, 2)


def test_a_change_during_the_send_is_sent_again() -> None:
    timers = ManualTimers()
    sent: list[int] = []

    def send() -> bool:
        sent.append(1)
        if len(sent) == 1:
            window.note_change()
        return True

    window = AnnounceWindow(send, timers)
    window.note_change()
    timers.fire()
    assert len(sent) == 2


def test_without_a_running_timer_every_change_is_sent() -> None:
    timers = ManualTimers()
    timers.open = False
    sent: list[int] = []
    for scheduler in (timers, None):
        window = AnnounceWindow(lambda: not sent.append(1), scheduler)
        window.note_change()
        window.note_change()
    assert len(sent) == 4


def test_close_waits_for_a_send_in_progress() -> None:
    entered, release, closed = threading.Event(), threading.Event(), threading.Event()

    def send() -> bool:
        entered.set()
        return release.wait(5)

    window = AnnounceWindow(send, None)
    sender = threading.Thread(target=window.note_change)
    sender.start()
    assert entered.wait(5)
    closer = threading.Thread(target=lambda: (window.close_window(5.0), closed.set()))
    closer.start()
    assert not closed.wait(0.1)
    release.set()
    assert closed.wait(5)
    window.note_change()
    sender.join(5)
    closer.join(5)


def test_a_failed_send_is_retried_with_growing_delay_until_it_succeeds() -> None:
    timers = ManualTimers()
    results = iter([False, False, False, False, False, True])
    delays: list[float] = []
    window = AnnounceWindow(lambda: next(results), timers)
    window.note_change()
    while timers.armed:
        delays.append(next(iter(timers.armed.values()))[1])
        timers.fire()
    assert delays == [1.0, 2.0, 4.0, 8.0, 10.0, 1.0]
    assert next(results, None) is None


def test_a_peer_coming_online_gets_a_second_announce_with_the_same_list(tmp_path: Path) -> None:
    spaces = seed(tmp_path, 1)
    node = Node(tmp_path)
    try:
        node.bind()
        node.timers.fire()
        node.native.announces.clear()
        node.runtime._process_peer_liveliness(  # noqa: SLF001 - the liveliness edge of a peer
            TransportSample(KeySpace().actor_liveliness("node-b"), b"")
        )
        assert node.native.announces == [spaces]
        node.timers.fire()
        assert node.native.announces == [spaces, spaces]
        node.timers.fire()
        assert len(node.native.announces) == 2
    finally:
        node.close()


def test_removing_spaces_one_by_one_ends_with_an_empty_list(tmp_path: Path) -> None:
    spaces = seed(tmp_path.resolve(), 3)
    node = Node(tmp_path.resolve())
    try:
        node.bind()
        node.timers.fire()
        for left in (2, 1, 0):
            node.runtime.purge_space(spaces[left])
            node.timers.fire()
            node.timers.fire()
            assert node.native.announces[-1] == sorted(spaces[:left])
    finally:
        node.close()


def test_a_failed_put_is_logged_once_and_sent_later(tmp_path: Path) -> None:
    spaces = seed(tmp_path, 1)
    node = Node(tmp_path)
    try:
        node.native.refuse_puts = True
        node.bind()
        node.timers.fire()
        node.timers.fire()
        assert node.native.announces == []
        assert len(node.events("orgfs.announce.failed")) == 1
        node.native.refuse_puts = False
        node.timers.fire()
        assert node.native.announces == [spaces]
    finally:
        node.close()


def test_a_send_that_raises_counts_as_failed_and_is_retried() -> None:
    timers = ManualTimers()
    calls: list[int] = []

    def send() -> bool:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("no session")
        return True

    window = AnnounceWindow(send, timers)
    window.note_change()
    timers.fire()
    assert len(calls) == 2
    timers.fire()
    window.note_change()
    assert len(calls) == 3


def test_a_peer_seen_while_subscribing_does_not_get_an_empty_list(tmp_path: Path) -> None:
    spaces = seed(tmp_path, 2)
    node = Node(tmp_path)

    start = node.runtime._start_directory_ingress  # noqa: SLF001

    def start_and_replay() -> None:
        start()
        node.runtime._process_peer_liveliness(  # noqa: SLF001 - the replayed history
            TransportSample(KeySpace().actor_liveliness("node-b"), b"")
        )

    node.runtime._start_directory_ingress = start_and_replay  # noqa: SLF001
    try:
        node.bind()
        node.timers.fire()
        assert node.native.announces == [sorted(spaces), sorted(spaces)]
    finally:
        node.close()


def test_the_withdrawal_follows_an_announce_in_flight(tmp_path: Path) -> None:
    spaces = seed(tmp_path, 1)
    node = Node(tmp_path)
    node.bind()
    node.timers.fire()
    entered, release = threading.Event(), threading.Event()
    put = node.native.put

    def slow_put(key: str, payload: bytes) -> None:
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        put(key, payload)

    node.native.put = slow_put
    sender = threading.Thread(target=node.runtime._request_announce)  # noqa: SLF001
    sender.start()
    assert entered.wait(5)
    closer = threading.Thread(target=node.close)
    closer.start()
    closer.join(0.2)
    assert closer.is_alive()
    release.set()
    sender.join(5)
    closer.join(10)
    assert node.native.announces[-2:] == [spaces, []]


def test_a_peer_coming_online_in_an_open_window_still_gets_two_sends() -> None:
    timers = ManualTimers()
    sent: list[int] = []
    window = AnnounceWindow(lambda: not sent.append(1), timers)
    window.note_change()
    window.note_change(repeat=True)
    assert len(sent) == 1
    for expected in (2, 3, 3):
        timers.fire()
        assert len(sent) == expected


def test_retry_peer_and_change_share_one_send_and_the_newest_list_arrives_last() -> None:
    timers = ManualTimers()
    lists = ["A"]
    received: list[str] = []
    sending: list[int] = []
    overlaps: list[int] = []
    entered, release = threading.Event(), threading.Event()

    def send() -> bool:
        snapshot = lists[-1]
        overlaps.extend(sending)
        sending.append(1)
        if snapshot == "A" and received:
            entered.set()
            assert release.wait(5)
        sending.pop()
        received.append(snapshot if len(received) else "failed")
        return len(received) > 1

    window = AnnounceWindow(send, timers)
    window.note_change()
    window.note_change(repeat=True)
    assert received == ["failed"]
    retry = threading.Thread(target=timers.fire)
    retry.start()
    assert entered.wait(5)
    lists.append("B")
    window.note_change()
    window.note_change(repeat=True)
    timers.fire()
    assert received == ["failed"]
    release.set()
    retry.join(5)
    assert received == ["failed", "A"]
    timers.fire()
    timers.fire()
    timers.fire()
    assert received == ["failed", "A", "B", "B"]
    assert overlaps == []

    entered.clear()
    release.clear()
    lists.append("A")
    last = threading.Thread(target=window.note_change)
    last.start()
    assert entered.wait(5)
    closer = threading.Thread(target=lambda: window.close_window() and received.append("withdrawn"))
    closer.start()
    window.note_change(repeat=True)
    timers.fire()
    release.set()
    last.join(5)
    closer.join(5)
    timers.fire()
    assert received[-2:] == ["A", "withdrawn"]
    assert overlaps == []
