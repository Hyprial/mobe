"""One slow or silent device must not cost another device its reply."""

from dataclasses import replace
import threading
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.direct_users import owner
from mobe.identity import EncryptionKey
from mobe.kernel import MachineIdentity
from tests.daemon.transport.inbox.test_user_return import ASKER, HERE
from tests.daemon.transport.owner.test_return import homes, original

__all__ = ["homes"]


def _wait(condition, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


def _silent_devices(a, b, bus, tmp_path, monkeypatch, count):
    """Give ``a`` more devices of the same account that take a question and never answer."""
    known, silent = a.routes[0], []
    for index in range(count):
        uid = f"{index + 1:x}" * 32
        root = tmp_path / f"silent-{index}"
        root.mkdir(mode=0o700)
        key = EncryptionKey.Store(
            state_dir=root, kind="user", subject=a.user_id, device_uid=uid,
            identity=MachineIdentity("known", "test", "test"),
        ).ensure()
        node = "d." + uid
        silent.append(node)
        peer = {**known.peer, "deviceId": node, "serverPublic": "s" + node, "masterPublic": "m" + node}
        a.routes = (replace(known, peer=peer), *a.routes)
        a.directory.append(SimpleNamespace(
            device_id=node, device_uid=uid, server_public="s" + node, client_public="m" + node, owner="alice",
            key_generation=1, encryption_key_id=key["keyId"], encryption_public_key=key["publicKey"],
        ))
        original(a, b, proof=False, origin=node, label=f"silent-{index}")
    keys = {a.exchange._key(node) for node in silent}
    released, lock, waiting, most = threading.Event(), threading.Lock(), [], []
    real_query = bus.query

    def query(key, frame, **options):
        if key not in keys:
            return real_query(key, frame, **options)
        with lock:
            waiting.append(key)
            most.append(list(waiting))
        released.wait(20)
        with lock:
            waiting.remove(key)
        return []

    monkeypatch.setattr(bus, "query", query)
    return released, most


def test_a_device_that_reads_the_roster_slowly_gets_its_reply_in_one_turn(homes, monkeypatch):
    a, b, bus = homes
    reply = original(a, b)
    elapsed, asks = 0, []
    routes, real_query = owner.routes_for, bus.query

    def slow_routes(app, **options):
        nonlocal elapsed
        if app is b:
            elapsed += 8
        return routes(app, **options)

    def query(*args, **options):
        start = elapsed
        answers = real_query(*args, **options)
        asks.append(elapsed - start)
        return answers if asks[-1] < options["timeout"] else []

    monkeypatch.setattr(owner, "routes_for", slow_routes)
    monkeypatch.setattr(bus, "query", query)
    a.exchange.sync()
    assert asks == [16, 24]
    assert b._inbox.has_received(reply.message_id)


def test_three_silent_devices_do_not_delay_a_fourth(homes, tmp_path, monkeypatch):
    a, b, bus = homes
    released, _most = _silent_devices(a, b, bus, tmp_path, monkeypatch, 3)
    reply = original(a, b)
    try:
        a.exchange.start()
        assert _wait(lambda: b._inbox.has_received(reply.message_id), 4)
    finally:
        released.set()


def test_at_most_four_devices_are_served_at_once_and_each_by_one_job(homes, tmp_path, monkeypatch):
    a, b, bus = homes
    released, most = _silent_devices(a, b, bus, tmp_path, monkeypatch, 5)
    try:
        a.exchange._start_pass()
        assert _wait(lambda: most and len(most[-1]) == 4, 4)
        a.exchange._start_pass()
        time.sleep(0.2)
        assert max(map(len, most)) == 4
        assert all(len(set(keys)) == len(keys) for keys in most)
        served = set(most[-1])
        released.set()
        assert _wait(lambda: not any(job.is_alive() for job in a.exchange._jobs.values()), 4)
        a.exchange._start_pass()
        assert _wait(lambda: {key for keys in most for key in keys} > served, 4)
    finally:
        released.set()


def test_a_reply_that_arrived_after_the_wait_ended_is_not_stored_twice(homes, monkeypatch):
    a, b, bus = homes
    reply = original(a, b)
    real_query, late = bus.query, []

    def query(key, frame, **options):
        answers = real_query(key, frame, **options)
        late.append(True)
        return [] if len(late) == 2 else answers

    monkeypatch.setattr(bus, "query", query)
    a.exchange.sync()
    assert b._inbox.has_received(reply.message_id)
    a.exchange.sync()
    a.exchange.sync()
    assert len(late) == 4
    assert [m.message_id for m in b._inbox.pending_messages(ASKER)] == [reply.message_id]


def test_closing_does_not_wait_for_a_silent_device(homes, tmp_path, monkeypatch):
    a, b, bus = homes
    released, most = _silent_devices(a, b, bus, tmp_path, monkeypatch, 2)
    logs = []
    a._log_trace = lambda *args, **kwargs: logs.append(kwargs["reason"])
    try:
        a.exchange.start()
        assert _wait(lambda: most and len(most[-1]) == 2, 4)
        started = time.monotonic()
        exchange = a.exchange
        exchange.close()
        del a.exchange
        assert time.monotonic() - started < 15
        jobs = [job for job in exchange._jobs.values() if job.is_alive()]
        assert len(jobs) == 2 and all(job.daemon for job in jobs)
        released.set()
        for job in jobs:
            job.join(timeout=5)
        assert not any(job.is_alive() for job in jobs) and logs == []
    finally:
        released.set()


def test_repeated_failures_are_counted_at_growing_steps(homes):
    a, b, bus = homes
    original(a, b)
    logs = []
    a._log_trace = lambda _level, event, **fields: logs.append((event, fields["reason"], fields.get("count")))
    bus.offline = True
    for _ in range(9):
        a.exchange.sync()
    bus.offline = False
    a.exchange.sync()
    a.exchange.sync()
    event = "group.application.route"
    assert logs == [(event, "no_answer_from_peer", n) for n in (1, 2, 4, 8)] + [(event, "clear", 9)]
    assert a.exchange._failures == {} and HERE in a.exchange.delivered


@pytest.mark.parametrize("arrived", [False, True], ids=["not-arrived", "already-arrived"])
def test_a_reply_being_sent_when_the_daemon_stops_is_delivered_once_after_restart(homes, monkeypatch, arrived):
    a, b, bus = homes
    reply = original(a, b)
    real_query, sending, released, asks = bus.query, threading.Event(), threading.Event(), []

    def query(key, frame, **options):
        asks.append(key)
        if len(asks) != 2:
            return real_query(key, frame, **options)
        if arrived:
            real_query(key, frame, **options)
        sending.set()
        released.wait(20)
        return []

    monkeypatch.setattr(bus, "query", query)
    stopped = a.exchange
    try:
        stopped.start()
        assert sending.wait(4)
        started = time.monotonic()
        stopped.close()
        assert time.monotonic() - started < 15
        assert b._inbox.has_received(reply.message_id) is arrived
        a.exchange = owner.OwnerExchange(a.dm)
        a.exchange.sync()
        a.exchange.sync()
        assert [m.message_id for m in b._inbox.pending_messages(ASKER)] == [reply.message_id]
    finally:
        released.set()
        for job in stopped._jobs.values():
            job.join(timeout=5)
