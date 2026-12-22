import logging
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack, closing, contextmanager
from queue import Queue
from threading import Event

import pytest

from mobe.core.edge.adapters.transport.transport.native.selection import build_native_transport

PUBSUB = "mobe/v1/inbox/actor/message"
QUERY = "mobe/v1/org/request/node"
OTHER_QUERY = "mobe/v1/org/request/other"


@pytest.fixture(scope="module")
def config_type():
    with closing(build_native_transport(None, implementation="python")) as transport:
        return type(transport.config)


@pytest.fixture(params=["python", "rust"])
def open_transport(request, config_type):
    @contextmanager
    def open_session(**kwargs):
        with closing(build_native_transport(
            config_type.from_environment(), implementation=request.param, **kwargs
        )) as transport:
            yield transport

    return open_session


def _set_override(monkeypatch, name, override):
    if override is None:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, override)


@pytest.mark.parametrize("override", [None, "0.05"])
@pytest.mark.parametrize("operation", ["put", "get"])
def test_lock_wait_during_rebuild(monkeypatch, open_transport, override, operation):
    _set_override(monkeypatch, "MOBE_ZENOH_LOCK_WAIT_SECONDS", override)
    entered, release = Event(), Event()

    def pause_rebuild():
        entered.set()
        assert release.wait(5)

    with open_transport() as transport, ThreadPoolExecutor(2) as pool, ExitStack() as cleanup:
        if transport.implementation == "rust":
            cleanup.callback(transport._native.on_rebuild(pause_rebuild).close)
        else:
            cleanup.callback(transport.on_rebuild(pause_rebuild))
        rebuild = pool.submit(transport.reconfigure_connect, ())
        try:
            assert entered.wait(2)
            if operation == "put":
                waiting = pool.submit(transport.put, PUBSUB, b"data")
            else:
                waiting = pool.submit(transport.get, QUERY, timeout=3)
            if override is None:
                assert not wait([waiting], timeout=0.15).done
            else:
                assert wait([waiting], timeout=1).done, "operation ignored the configured lock wait"
                with pytest.raises((TimeoutError, RuntimeError), match=r"(?i)time.?out|wait"):
                    waiting.result()
        finally:
            release.set()
        rebuild.result(timeout=2)
        if override is None:
            waiting.result(timeout=2)


@pytest.mark.parametrize("override", [None, "0"])
def test_put_slow_threshold(monkeypatch, open_transport, override):
    _set_override(monkeypatch, "MOBE_ZENOH_PUT_SLOW_SECONDS", override)
    events = []
    with open_transport(event_sink=lambda name, fields: events.append((name, fields))) as transport:
        transport.put(PUBSUB, b"data")
    slow_puts = [fields for name, fields in events if name == "zenoh.put.slow"]
    if override is None:
        assert slow_puts == []
    else:
        (fields,) = slow_puts
        assert fields["key"] == PUBSUB
        assert fields["elapsedSeconds"] > 0
        assert fields["thresholdSeconds"] == 0


@pytest.mark.parametrize("with_sink", [False, True])
def test_slow_put_logs_one_warning(monkeypatch, open_transport, caplog, with_sink):
    monkeypatch.setenv("MOBE_ZENOH_PUT_SLOW_SECONDS", "0")
    events = []
    sink = (lambda name, fields: events.append((name, fields))) if with_sink else None
    with open_transport(event_sink=sink) as transport:
        transport.put(PUBSUB, b"data")
    (record,) = [r for r in caplog.records if r.getMessage().startswith("zenoh.put.slow ")]
    assert record.name == "mobe.core.edge.adapters.transport.transport.zenoh.transport"
    assert record.levelno == logging.WARNING
    assert record.key == PUBSUB
    assert record.elapsedSeconds > 0
    assert record.thresholdSeconds == 0
    assert record.getMessage() == (
        f"zenoh.put.slow {PUBSUB} took {record.elapsedSeconds:.1f}s (threshold 0.0s)"
    )
    assert [name for name, _ in events if name == "zenoh.put.slow"] == (
        ["zenoh.put.slow"] if with_sink else []
    )


@pytest.mark.parametrize("override,capacity", [(None, 4096), ("2", 2), ("0", None)])
def test_callback_queue_capacity(monkeypatch, open_transport, override, capacity):
    _set_override(monkeypatch, "MOBE_ZENOH_CALLBACK_QUEUE_CAPACITY", override)
    entered, release = Event(), Event()
    seen = Queue()

    def receive(sample):
        if sample.payload == b"start":
            entered.set()
            assert release.wait(10)
        seen.put(sample.payload)

    with open_transport() as transport:
        native = transport._native if transport.implementation == "rust" else transport
        registration = transport.subscribe(PUBSUB, receive, generation=1)
        queued = capacity or 4097
        try:
            transport.put(PUBSUB, b"start")
            assert entered.wait(2)
            for i in range(queued + 1):
                transport.put(PUBSUB, str(i).encode())
            assert native.callback_overflow_count() == (1 if capacity is not None else 0)
            release.set()
            assert seen.get(timeout=2) == b"start"
            for i in range(queued + (capacity is None)):
                assert seen.get(timeout=2) == str(i).encode()
        finally:
            release.set()
            registration.close()


@pytest.mark.parametrize(("name", "value"), [
    ("MOBE_ZENOH_LOCK_WAIT_SECONDS", "invalid"),
    ("MOBE_ZENOH_LOCK_WAIT_SECONDS", "nan"),
    ("MOBE_ZENOH_PUT_SLOW_SECONDS", "invalid"),
    ("MOBE_ZENOH_CALLBACK_QUEUE_CAPACITY", "1.5"),
    ("MOBE_ZENOH_QUERY_QUEUE_CAPACITY", "1.5"),
    ("MOBE_ZENOH_QUERY_QUEUE_CAPACITY", "0"),
])
def test_invalid_tuning_names_the_setting(monkeypatch, open_transport, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name), open_transport():
        pytest.fail("transport opened with invalid tuning")


def test_default_query_queue_capacity(monkeypatch, open_transport):
    _set_override(monkeypatch, "MOBE_ZENOH_QUERY_QUEUE_CAPACITY", None)
    with open_transport() as transport:
        if transport.implementation == "rust":
            assert transport._native.query_status() == ((4, 512),)
        else:
            assert transport._query_dispatcher._capacity == 512


def test_query_queue_capacity_is_shared(monkeypatch, open_transport):
    _set_override(monkeypatch, "MOBE_ZENOH_QUERY_QUEUE_CAPACITY", "1")
    entered, release = Queue(), Event()

    def answer(_selector):
        entered.put(None)
        assert release.wait(10)
        return b"reply"

    with open_transport() as transport, ThreadPoolExecutor(6) as pool, ExitStack() as cleanup:
        for key in (QUERY, OTHER_QUERY):
            cleanup.callback(transport.declare_queryable(key, answer, generation=1).close)
        active = [pool.submit(transport.get, QUERY, timeout=5) for _ in range(4)]
        try:
            for _ in active:
                entered.get(timeout=2)
            waiting = [pool.submit(transport.get, key, timeout=5) for key in (QUERY, OTHER_QUERY)]
            rejected, accepted = wait(waiting, timeout=2, return_when=FIRST_COMPLETED)
            assert len(rejected) == 1, "the sixth query should overflow the shared queue"
            assert rejected.pop().result() == []
        finally:
            release.set()
        for future in [*active, *accepted]:
            assert [sample.payload for sample in future.result(timeout=2)] == [b"reply"]
