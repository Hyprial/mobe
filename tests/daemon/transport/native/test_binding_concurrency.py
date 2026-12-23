"""Threading contract of the Rust transport binding (design section 2.3)."""

from __future__ import annotations

import faulthandler
import os
import select
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from queue import Empty, SimpleQueue

import pytest

from mobe._core import actors
from tests.daemon.transport.native.test_binding_transport import _endpoint, _transport

WAIT = 15.0
INBOX = "mobe/v1/inbox/actor/"
REQUEST = "mobe/v1/org/request/"


def _run_case(tmp_path, case: Callable, *args: str) -> None:
    env = {
        **os.environ,
        "MOBE_HOME": str(tmp_path / "home"),
        "MOBE_NETWORK_ISOLATED": "1",
    }
    completed = subprocess.run(
        [sys.executable, "-m", "tests.daemon.transport.native.test_binding_concurrency", case.__name__, *args],
        env=env, capture_output=True, text=True, timeout=75,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


@contextmanager
def _listen():
    for attempt in range(5):
        endpoint = _endpoint()
        try:
            listener = _transport(listen=[endpoint])
        except actors.transport.TransportNativeError as error:
            if attempt == 4 or "address already in use" not in str(error).lower():
                raise
        else:
            try:
                yield listener, endpoint
            finally:
                listener.close(WAIT)
            return


def _publish_until(transport, key: str, payload: bytes, received: threading.Event) -> None:
    deadline = time.monotonic() + WAIT
    while not received.is_set() and time.monotonic() < deadline:
        transport.put(key, payload)
        received.wait(0.05)
    assert received.is_set(), f"no delivery on {key}"


def _verify_reentry(kind: str) -> None:
    with _listen() as (listener, endpoint), ExitStack() as registrations:
        entered = threading.Event()
        outcome = SimpleQueue()
        spare = listener.subscribe(INBOX + "spare", lambda *_: None, 9)
        registrations.callback(spare.close)

        def reenter(*_args):
            if entered.is_set():
                return None
            entered.set()
            try:
                listener.put(INBOX + "reentrant", b"inside")
                assert listener.session_health()["state"] == "open"
                listener.set_endpoint_peers({})
                spare.close()
                assert listener.callback_overflow_count() == 0
            except Exception as error:
                outcome.put(error)
                raise
            outcome.put(None)
            return b"reply"

        if kind == "subscriber":
            key = INBOX + "reentry-trigger"
            registration = listener.subscribe(key, reenter, 11)
        else:
            key = REQUEST + "reentry"
            registration = listener.declare_queryable(key, reenter, 11)
        registrations.callback(registration.close)
        client = _transport(connect=[endpoint])
        registrations.callback(client.close, WAIT)
        if kind == "subscriber":
            _publish_until(client, key, b"trigger", entered)
        else:
            samples, errors = client.get(key, None, WAIT, False)
            assert errors == []
            assert [row[1] for row in samples] == [b"reply"], samples
        assert outcome.get(timeout=WAIT) is None


@pytest.mark.parametrize("kind", ["subscriber", "query-handler"])
def test_gil_01_transport_calls_are_reentrant(tmp_path, kind):
    _run_case(tmp_path, _verify_reentry, kind)


def _call_with_progress(
    operation: Callable,
    args: tuple,
    ready: threading.Event,
    release: threading.Event,
    *,
    window: tuple[float, float] = (0.0, float("inf")),
):
    """Count Python iterations in the given window after the target method's C-call event."""
    entered_at: float | None = None
    finished = threading.Event()
    progress = SimpleQueue()

    def profile(_frame, event, callable_object):
        nonlocal entered_at
        if callable_object is operation:
            entered_at = time.monotonic() if event == "c_call" else None

    def count() -> None:
        if not ready.wait(WAIT):
            return
        ticks = 0
        while not finished.is_set():
            started = entered_at
            if started is not None and window[0] <= time.monotonic() - started <= window[1]:
                ticks += 1
                if ticks == 100 and entered_at == started:
                    progress.put(ticks)
                    release.set()
                    return
            else:
                finished.wait(0.001)

    witness = threading.Thread(target=count, daemon=True)
    witness.start()
    previous_profile = sys.getprofile()
    sys.setprofile(profile)
    try:
        result = operation(*args)
    finally:
        sys.setprofile(previous_profile)
        finished.set()
        release.set()
        witness.join(WAIT)
    assert not witness.is_alive()
    assert not progress.empty(), "Python counter did not advance while the native call was blocked"
    return result


def _verify_query_progress(kind: str) -> None:
    with _listen() as (listener, endpoint), ExitStack() as registrations:
        ready = threading.Event()
        release = threading.Event()
        def wait_for_counter():
            ready.set()
            assert release.wait(WAIT), "counter did not release query handler"
            return b"reply"

        if kind == "query":
            key = "mobe/v1/org/fs/blob/progress"

            def reply(selector, payload):
                assert payload == b"request"
                return [(selector, wait_for_counter())]

            registration = listener.declare_query_handler(key, reply, 13)
            payload = b"request"
        else:
            key = REQUEST + "progress"
            registration = listener.declare_queryable(key, lambda _: wait_for_counter(), 13)
            payload = None
        registrations.callback(registration.close)
        client = _transport(connect=[endpoint])
        registrations.callback(client.close, WAIT)
        samples, errors = _call_with_progress(
            client.get, (key, payload, WAIT, True), ready, release
        )
        assert errors == []
        assert [row[1] for row in samples] == [b"reply"]


def _verify_liveliness_progress() -> None:
    """Liveliness can finish while another query on the same session is pending."""
    with _listen() as (listener, endpoint), ExitStack() as registrations:
        ready = threading.Event()
        release = threading.Event()
        key = REQUEST + "liveliness-blocker"
        liveliness_key = "mobe/v1/liveliness/actor/live"
        result = SimpleQueue()

        def hold_query(_selector):
            ready.set()
            assert release.wait(WAIT), "liveliness did not finish before the in-flight get"
            return b"released"

        registrations.callback(listener.declare_queryable(key, hold_query, 15).close)
        client = _transport(connect=[endpoint])
        registrations.callback(client.close, WAIT)
        registrations.callback(client.declare_liveliness(liveliness_key, 16).close)
        registrations.callback(release.set)

        def get():
            result.put(client.get(key, None, WAIT, False))

        pending = threading.Thread(target=get, daemon=True)
        pending.start()
        assert ready.wait(WAIT), "get did not reach the query handler"
        with ThreadPoolExecutor(max_workers=1) as executor:
            try:
                operation = executor.submit(client.get_liveliness, liveliness_key, WAIT)
                samples = operation.result(timeout=WAIT / 2)
                assert pending.is_alive()
            finally:
                release.set()
        pending.join(WAIT)
        assert not pending.is_alive()
        query_samples, errors = result.get_nowait()
        assert errors == []
        assert [row[1] for row in query_samples] == [b"released"]
        assert [row[0] for row in samples] == [liveliness_key]


def _serve_liveliness(endpoint: str, key: str) -> None:
    with ExitStack() as lifetime:
        peer = _transport(listen=[endpoint])
        lifetime.callback(peer.close, WAIT)
        lifetime.callback(peer.declare_liveliness(key, 16).close)
        print("ready", flush=True)
        sys.stdin.buffer.read(1)


def _verify_liveliness_wait_releases_gil() -> None:
    endpoint = _endpoint()
    key = "mobe/v1/liveliness/actor/gil-probe"
    with (
        subprocess.Popen(
            [sys.executable, "-m", __spec__.name, "_serve_liveliness", endpoint, key],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as peer,
        ExitStack() as lifetime,
    ):
        try:
            assert peer.stdout is not None
            readable, _, _ = select.select([peer.stdout], [], [], WAIT)
            assert readable and peer.stdout.readline() == b"ready\n", "liveliness peer did not start"
            client = _transport(connect=[endpoint], mode="client")
            lifetime.callback(client.close, WAIT)
            assert [row[0] for row in client.get_liveliness(key, WAIT)] == [key]

            peer.send_signal(signal.SIGSTOP)
            _, status = os.waitpid(peer.pid, os.WUNTRACED)
            assert os.WIFSTOPPED(status), "liveliness peer did not stop"
            ready = threading.Event()
            ready.set()
            timeout = 1.0
            started = time.monotonic()
            with pytest.raises(actors.transport.TransportTimeout):
                _call_with_progress(
                    client.get_liveliness,
                    (key, timeout),
                    ready,
                    threading.Event(),
                    window=(timeout / 4, timeout * 3 / 4),
                )
            assert time.monotonic() - started >= timeout * 0.9
        finally:
            if peer.poll() is None:
                peer.send_signal(signal.SIGCONT)
                peer.terminate()
                try:
                    peer.wait(timeout=WAIT)
                except subprocess.TimeoutExpired:
                    peer.kill()
                    peer.wait()


def _verify_close_progress() -> None:
    transport = _transport()
    ready = threading.Event()
    release = threading.Event()
    callback_finished = SimpleQueue()
    key = INBOX + "close-progress"

    def callback(*_args):
        ready.set()
        callback_finished.put(release.wait(WAIT))

    registration = transport.subscribe(key, callback, 17)
    try:
        transport.put(key, b"start")
        assert ready.wait(WAIT)
        _call_with_progress(transport.close, (WAIT + 5,), ready, release)
        assert callback_finished.get_nowait() is True
        assert transport.session_health()["closed"]
    finally:
        release.set()
        registration.close()
        transport.close(WAIT)


@pytest.mark.parametrize("kind", ["get", "query"])
def test_gil_02_query_wait_releases_gil(tmp_path, kind):
    _run_case(tmp_path, _verify_query_progress, kind)


def test_liveliness_completes_while_another_query_is_pending(tmp_path):
    _run_case(tmp_path, _verify_liveliness_progress)


@pytest.mark.skipif(os.name != "posix", reason="liveliness wait probe requires SIGSTOP")
def test_gil_02_liveliness_wait_releases_gil(tmp_path):
    _run_case(tmp_path, _verify_liveliness_wait_releases_gil)


def test_gil_02_close_wait_releases_gil(tmp_path):
    _run_case(tmp_path, _verify_close_progress)


def _verify_concurrent_declarations() -> None:
    transport = _transport()
    native_error = actors.transport.TransportNativeError
    declarations = SimpleQueue()
    retired = SimpleQueue()
    received = SimpleQueue()
    failures = SimpleQueue()
    workers = 4
    rounds = 6
    start = threading.Barrier(workers + 1, timeout=WAIT)

    def run(task, *args):
        try:
            start.wait()
            task(*args)
        except Exception as error:
            failures.put(error)

    def churn(worker):
        for index in range(rounds):
            generation = 100 + worker * rounds + index
            key = f"{INBOX}free-{generation}"

            def record(actual_key, payload, kind, actual_generation, expected=generation):
                received.put((expected, actual_key, payload, kind, actual_generation))

            deadline = time.monotonic() + WAIT
            while True:
                try:
                    registration = transport.subscribe(key, record, generation)
                    break
                except native_error as error:
                    assert str(error) == "transport unavailable"
                    assert time.monotonic() < deadline, "declaration never admitted"
                    time.sleep(0.01)
            declarations.put((generation, key, registration))
            try:
                transport.put(key, b"during-rebuild")
            except native_error as error:
                assert str(error) == "transport unavailable"
            if index % 2 == 0:
                registration.close()
                retired.put(generation)
            assert transport.session_health()["state"] in {"open", "rebuilding"}

    def rebuild():
        generation = transport.session_health()["generation"]
        for _ in range(rounds):
            transport.reconfigure_connect([])
            generation += 1
            assert transport.session_health()["generation"] == generation

    threads = [
        threading.Thread(target=run, args=(churn, index), daemon=True)
        for index in range(workers)
    ]
    threads.append(threading.Thread(target=run, args=(rebuild,), daemon=True))
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(WAIT * 2)
        assert not any(thread.is_alive() for thread in threads)
        errors = list(_drain(failures))
        assert errors == []
        live = {}
        keys = {}
        closed = set(_drain(retired))
        assert len(closed) == workers * rounds // 2
        for generation, key, registration in _drain(declarations):
            keys[generation] = key
            if generation not in closed:
                live[generation] = registration
        assert len(keys) == workers * rounds
        transport.reconfigure_connect([])
        for key in keys.values():
            transport.put(key, b"after-rebuild")
        pending = set(live)
        deadline = time.monotonic() + WAIT
        while pending:
            try:
                expected, key, payload, kind, generation = received.get(
                    timeout=max(0, deadline - time.monotonic())
                )
            except Empty as error:
                raise AssertionError(f"registrations lost after rebuild: {sorted(pending)}") from error
            assert (key, kind, generation) == (keys[expected], "put", expected)
            if payload == b"after-rebuild":
                assert expected in pending, f"retired or duplicate registration {expected}"
                pending.remove(expected)
        for registration in live.values():
            registration.close()
    finally:
        transport.close(WAIT)
    for expected, key, payload, kind, generation in _drain(received):
        assert (key, payload, kind, generation) == (keys[expected], b"during-rebuild", "put", expected)


def _drain(queue):
    while not queue.empty():
        yield queue.get_nowait()


def _verify_declaration_during_rebuild() -> None:
    transport = _transport()
    ready = threading.Event()
    release = threading.Event()
    outcome = SimpleQueue()

    def pause_install():
        ready.set()
        release.wait(WAIT)

    def reconfigure():
        transport.reconfigure_connect([])
        outcome.put(transport.session_health()["generation"])

    hook = transport.on_rebuild(pause_install)
    worker = threading.Thread(target=reconfigure, daemon=True)
    try:
        worker.start()
        assert ready.wait(WAIT)
        registration = _call_with_progress(
            transport.declare_liveliness,
            ("mobe/v1/liveliness/actor/rebuild", 19),
            ready,
            release,
            window=(0.25, WAIT / 2),
        )
        registration.close()
        assert outcome.get(timeout=WAIT) == 1
    finally:
        release.set()
        worker.join(WAIT)
        hook.close()
        transport.close(WAIT)


def test_gil_02_declaration_wait_releases_gil(tmp_path):
    _run_case(tmp_path, _verify_declaration_during_rebuild)


def _verify_close_during_rebuild() -> None:
    transport = _transport()
    rebuilding = threading.Event()
    release = threading.Event()
    outcome = SimpleQueue()
    closed_error = actors.transport.TransportClosed

    def pause_install():
        rebuilding.set()
        assert release.wait(WAIT), "close did not finish while reconfigure was in flight"

    def reconfigure():
        try:
            transport.reconfigure_connect([])
        except Exception as error:
            outcome.put(error)
        else:
            outcome.put(None)

    hook = transport.on_rebuild(pause_install)
    worker = threading.Thread(target=reconfigure, daemon=True)
    try:
        worker.start()
        assert rebuilding.wait(WAIT)
        try:
            transport.close(WAIT)
            assert transport.session_health()["closed"]
        finally:
            release.set()
        worker.join(WAIT)
        assert not worker.is_alive()
        result = outcome.get_nowait()
        assert result is None or isinstance(result, closed_error), result
        assert transport.session_health()["closed"], "in-flight reconfigure reopened a closed transport"
        with pytest.raises(closed_error):
            transport.put(INBOX + "after-close", b"must be rejected")
    finally:
        hook.close()
        transport.close(WAIT)


def test_free_01_concurrent_declarations_survive_reconfigure(tmp_path):
    _run_case(tmp_path, _verify_concurrent_declarations)


def test_free_01_closed_transport_stays_closed_during_reconfigure(tmp_path):
    _run_case(tmp_path, _verify_close_during_rebuild)


def _verify_parallel_lanes() -> None:
    transport = _transport()
    started = threading.Event()
    signal = threading.Event()
    outcome = SimpleQueue()

    def wait_for_second(*_args):
        started.set()
        outcome.put(signal.wait(WAIT))

    try:
        with ExitStack() as registrations:
            first = transport.subscribe(INBOX + "lane-a", wait_for_second, 101)
            registrations.callback(first.close)
            second = transport.subscribe(INBOX + "lane-b", lambda *_: signal.set(), 102)
            registrations.callback(second.close)
            transport.put(INBOX + "lane-a", b"first")
            assert started.wait(WAIT)
            transport.put(INBOX + "lane-b", b"second")
            assert outcome.get(timeout=WAIT + 5) is True, "lane A timed out waiting for lane B"
    finally:
        transport.close(WAIT)


def test_free_02_callback_lanes_run_concurrently(tmp_path):
    _run_case(tmp_path, _verify_parallel_lanes)


def test_free_03_import_keeps_gil_disabled(tmp_path):
    interpreter = os.environ.get("MOBE_CONFORMANCE_FT_PYTHON")
    stage = os.environ.get("MOBE_CONFORMANCE_FT_PATH")
    if not interpreter or not stage:
        pytest.skip(
            "BLOCKED: FREE-03 needs a free-threaded interpreter and version-specific extension; "
            "set MOBE_CONFORMANCE_FT_PYTHON and MOBE_CONFORMANCE_FT_PATH"
        )
        return
    env = {key: value for key, value in os.environ.items() if key not in ("PYTHON_GIL", "PYTHONPATH")}
    probe = """
import sys
import sysconfig

assert sysconfig.get_config_var('Py_GIL_DISABLED') == 1, 'interpreter is not free-threaded'
assert not sys._is_gil_enabled(), 'GIL was enabled before import'
sys.path.insert(0, sys.argv[1])
from mobe._core import actors
assert actors.transport.TRANSPORT_ABI_VERSION == 1
assert not sys._is_gil_enabled(), 'import enabled the GIL'
"""
    completed = subprocess.run(
        [interpreter, "-I", "-c", probe, stage],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=WAIT,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


if __name__ == "__main__":
    faulthandler.dump_traceback_later(60, exit=True)
    globals()[sys.argv[1]](*sys.argv[2:])
