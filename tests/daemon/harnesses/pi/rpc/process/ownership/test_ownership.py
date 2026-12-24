from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

import asyncio
import queue
import threading
import time
import pytest
from mobe.core.runtime.harness.streaming import StreamingTurnProcess
from mobe.core.runtime.harness.streaming import process as streaming_process
from mobe.core.runtime.harness.streaming.protocol import _OBSERVER_STOP
from tests.support.actor_hosts import new_actor_host


class _HeldEnterClient:
    def __init__(self, entered: threading.Event, release: threading.Event) -> None:
        self._entered = entered
        self._release = release

    async def __aenter__(self) -> "_HeldEnterClient":
        self._entered.set()
        assert await asyncio.to_thread(self._release.wait, 5.0)
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def query(self, _prompt: str) -> None:
        return None

    async def receive_response(self):  # type: ignore[no-untyped-def]
        if False:
            yield None

    async def interrupt(self) -> None:
        return None


def _failed_stop_process(
    thread_name: str,
) -> tuple[StreamingTurnProcess, threading.Event, threading.Event]:
    entered = threading.Event()
    release = threading.Event()
    process = StreamingTurnProcess(
        harness="pi",
        label="failed-stop pi RPC",
        client_factory=lambda: _HeldEnterClient(entered, release),
        thread_name=thread_name,
        stop_timeout_seconds=0.01,
        force_stop=lambda: None,
        force_stopped=lambda: False,
        force_stop_join_seconds=0.01,
        on_turn_failure=lambda _failure: None,
        actor_host=new_actor_host(),
    )
    assert entered.wait(timeout=2.0)
    return process, entered, release


def _cleanup_failed_stop(*processes: tuple[StreamingTurnProcess, threading.Event]) -> None:
    for _process, release in processes:
        release.set()
    unfinished: list[str] = []
    for process, _release in processes:
        process._thread.join(timeout=2.0)
        if process._thread.is_alive():
            unfinished.append(f"{process._thread.name}: native thread")
        observer = process._observer_thread
        if observer is not None and observer.is_alive():
            with process._observer_admission_lock:
                process._observer_stop_requested.set()
                assert process._observer_queue is not None
                try:
                    process._observer_queue.put_nowait(_OBSERVER_STOP)
                except queue.Full:
                    pass
            observer.join(timeout=2.0)
            if observer.is_alive():
                unfinished.append(f"{process._thread.name}: observer")
        if not process._turn_runtime_drained.is_set() and not process._turn_runtime.drain(2.0):
            unfinished.append(f"{process._thread.name}: turn runtime")
    assert unfinished == []

def _owned_auxiliary_threads(
    process: StreamingTurnProcess, before: set[threading.Thread]
) -> tuple[threading.Thread, ...]:
    observer = process._observer_thread
    relay = process._turn_runtime._relay._thread
    runtime_actors = tuple(
        thread
        for thread in threading.enumerate()
        if thread not in before and thread.name.startswith("_RuntimeActor-")
    )
    assert observer is not None and observer not in before
    assert relay not in before
    # ABI engines run actors on the extension's threads, not Python ones.
    assert not runtime_actors
    return (observer, relay)


def test_failed_native_stop_still_reclaims_every_auxiliary_thread() -> None:
    before = set(threading.enumerate())
    process, _entered, release = _failed_stop_process("failed-stop-owned-threads")
    owned = _owned_auxiliary_threads(process, before)
    try:
        with pytest.raises(RuntimeError, match="did not stop after forced cleanup"):
            process.stop()

        # stop() signals observer shutdown, but joins it against the same 0.01s
        # budget the failed stop already spent, so the observer can still be a
        # few milliseconds from exiting when stop() raises. Assert the thread is
        # reclaimed within a real deadline rather than on the very next
        # instruction: a leaked observer never exits, a late one settles fast.
        deadline = time.monotonic() + 2.0
        while any(thread.is_alive() for thread in owned):
            assert time.monotonic() < deadline, (
                "auxiliary threads leaked after a failed stop: "
                f"{[thread.name for thread in owned if thread.is_alive()]}"
            )
            time.sleep(0.005)
    finally:
        _cleanup_failed_stop((process, release))


def test_idle_failure_observer_blocks_until_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class CountingQueue(queue.Queue):
        def __init__(self, maxsize: int = 0) -> None:
            super().__init__(maxsize)
            self.get_calls = 0

        def get(self, *args: object, **kwargs: object) -> object:
            self.get_calls += 1
            return super().get(*args, **kwargs)

    monkeypatch.setattr(streaming_process.queue, "Queue", CountingQueue)
    client_release = threading.Event()
    client_release.set()
    process = StreamingTurnProcess(
        harness="pi",
        label="idle-observer pi RPC",
        client_factory=lambda: _HeldEnterClient(threading.Event(), client_release),
        thread_name="idle-observer",
        on_turn_failure=lambda _failure: None,
    actor_host_fallback=standalone_actor_host_registry)
    observer_queue = process._observer_queue
    assert isinstance(observer_queue, CountingQueue)
    try:
        time.sleep(0.25)
        assert observer_queue.get_calls <= 2
    finally:
        # This process never enters its client, so its ordinary close command
        # wakes the pump and the observer sentinel wakes the auxiliary thread.
        process.stop()
    assert process._observer_thread is not None
    assert not process._observer_thread.is_alive()


def test_twenty_failed_stop_cycles_keep_thread_growth_to_one_generation() -> None:
    generations: list[tuple[threading.Thread, ...]] = []
    processes: list[tuple[StreamingTurnProcess, threading.Event]] = []
    try:
        for _index in range(20):
            before = set(threading.enumerate())
            process, _entered, release = _failed_stop_process(
                "same-harness-failed-stop"
            )
            processes.append((process, release))
            generations.append(_owned_auxiliary_threads(process, before))
            with pytest.raises(
                RuntimeError, match="did not stop after forced cleanup"
            ):
                process.stop()
            release.set()
            process._thread.join(timeout=2.0)

        leaked = [
            thread
            for generation in generations
            for thread in generation
            if thread.is_alive()
        ]
        assert len(leaked) <= len(generations[-1])
    finally:
        _cleanup_failed_stop(*processes)


def test_stop_without_force_hook_raises_instead_of_silently_leaving_thread() -> None:
    """#84 D2: a bounded stop that failed must not report success."""

    entered = threading.Event()
    release = threading.Event()

    class BlockedClient:
        async def __aenter__(self) -> "BlockedClient":
            entered.set()
            assert await asyncio.to_thread(release.wait, 2.0)
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def query(self, _prompt: str) -> None:
            return None

        async def receive_response(self):  # type: ignore[no-untyped-def]
            if False:
                yield None

        async def interrupt(self) -> None:
            return None

    process = StreamingTurnProcess(
        harness="pi",
        label="test pi RPC",
        client_factory=BlockedClient,
        thread_name="test-pi-stop-without-force",
        stop_timeout_seconds=0.01,
        actor_host=new_actor_host(),
    )
    try:
        assert entered.wait(timeout=2.0)
        with pytest.raises(RuntimeError, match="no force-stop hook"):
            process.stop()
        assert process._thread.is_alive()
    finally:
        _cleanup_failed_stop((process, release))
