# Decision record (file header; no inline comments by repository rule):
# - Runs in a fresh interpreter (python -m ...guard_scenarios <root> <out>) so
#   the guard owns the process-wide turn observer and primitive patches, even
#   when the calling pytest process runs under MOBE_TURN_GUARD itself.
# - The fixture tree under <root> mimics the repository: src/mobe holds the
#   "product" waits, tests holds a test double. Real engine cells
#   (reference-abi backend) and a real EffectLane run every scenario, so the
#   product hook in AbiEngine._factory is exercised, not bypassed.
# - Every patched primitive has one blocking scenario and, where the patch has
#   a fast path, one scenario that takes it; outside() repeats the blocking
#   waits off any turn. Blocking scenarios time out instead of waiting on
#   another thread, and the threads and processes they join or wait on are
#   created in main, so every outcome is deterministic.
"""Drive the turn guard over positive and negative actor scenarios."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

PRODUCT = '''
import queue
import subprocess
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor


def _await_reply(event):
    return event.wait(0.02)


def second_helper():
    return _await_reply(threading.Event())


def first_helper():
    return second_helper()


def injected_wait():
    threading.Event().wait(0.02)


def outside(fixture):
    threading.Event().wait(0.01)
    fixture.condition()
    fixture.queue_wait()
    time.sleep(0.01)
    fixture.future_wait()
    fixture.alive.join(0.01)
    fixture.popen_wait()


class Fixture:
    def __init__(self):
        self.cell = None
        self.callback = None
        self.double = None
        self.lane = None
        self.executors = []
        self.threads = []
        self.pending = threading.Event()

    def direct(self):
        threading.Event().wait(0.02)

    def two_helpers(self):
        first_helper()

    def injected(self):
        self.callback()

    def state_call(self):
        self.cell.tell("noop")
        return self._state_call()

    def _state_call(self):
        return self.pending.wait(0.05)

    def noop(self):
        return None

    def set_event(self):
        event = threading.Event()
        event.set()
        return event.wait()

    def condition(self):
        condition = threading.Condition()
        with condition:
            return condition.wait(0.01)

    def queue_wait(self):
        try:
            return queue.Queue().get(timeout=0.01)
        except queue.Empty:
            return None

    def queue_ready(self):
        ready = queue.Queue()
        ready.put(1)
        return ready.get()

    def queue_nowait(self):
        try:
            return queue.Queue().get(block=False)
        except queue.Empty:
            return None

    def sleep(self):
        time.sleep(0.01)

    def sleep_zero(self):
        time.sleep(0)

    def future_wait(self):
        try:
            return Future().result(timeout=0.01)
        except TimeoutError:
            return None

    def join_alive(self):
        self.alive.join(0.01)

    def join_done(self):
        self.finished.join()

    def popen_wait(self):
        try:
            return self.process.wait(0.01)
        except subprocess.TimeoutExpired:
            return None

    def popen_done(self):
        return self.exited.wait()

    def start_thread(self):
        worker = threading.Thread(target=lambda: None)
        worker.start()
        self.threads.append(worker)

    def submit(self):
        executor = ThreadPoolExecutor(max_workers=1)
        self.executors.append(executor)
        executor.submit(lambda: None)

    def done_future(self):
        future = Future()
        future.set_result(1)
        return future.result()

    def try_lock(self):
        lock = threading.Lock()
        lock.acquire()
        try:
            return lock.acquire(blocking=False)
        finally:
            lock.release()

    def call_double(self):
        self.double()

    def effect(self):
        from mobe.kernel import EffectRequest
        self.lane.submit(EffectRequest("op-1", 1, 0.02))
'''

DOUBLE = '''
import time


def slow_double():
    time.sleep(0.02)
'''

SCENARIOS = ("direct", "two_helpers", "injected", "state_call", "start_thread", "submit",
             "done_future", "try_lock", "call_double", "effect", "set_event", "condition",
             "queue_wait", "queue_ready", "queue_nowait", "sleep", "sleep_zero", "future_wait",
             "join_alive", "join_done", "popen_wait", "popen_done")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(root: Path, out: Path) -> int:
    os.environ["MOBE_ACTOR_BACKEND"] = "reference-abi"
    product_dir = root / "src" / "mobe"
    product_dir.mkdir(parents=True)
    (root / "tests").mkdir()
    (product_dir / "fixture_turns.py").write_text(PRODUCT, encoding="utf-8")
    (root / "tests" / "fixture_double.py").write_text(DOUBLE, encoding="utf-8")
    product = _load("fixture_turns", product_dir / "fixture_turns.py")
    double = _load("fixture_double", root / "tests" / "fixture_double.py")

    from mobe.kernel import ActorSpec, AdmissionResult, create_actor_host
    from tests.support.turn_guard import TurnGuard

    guard = TurnGuard(root, threshold=0.0)
    guard.install()
    host = create_actor_host()
    fixture = product.Fixture()
    fixture.callback = product.injected_wait
    fixture.double = double.slow_double
    release = threading.Event()
    fixture.alive = threading.Thread(target=release.wait)
    fixture.alive.start()
    fixture.finished = threading.Thread(target=lambda: None)
    fixture.finished.start()
    fixture.finished.join()
    fixture.process = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                                       stdin=subprocess.PIPE)
    fixture.exited = subprocess.Popen([sys.executable, "-c", ""])
    fixture.exited.wait()
    settled = threading.Event()

    def execute(payload):
        threading.Event().wait(payload)
        return payload

    def complete(done):
        settled.set()
        fixture.lane.acknowledge(done.operation_id, done.generation)
        return AdmissionResult.ACCEPTED

    fixture.lane = host.effect_lane(name="fixture-lane", execute=execute, complete=complete)

    def build():
        def handler(command):
            return getattr(fixture, command)()
        return handler

    fixture.cell = host.spawn(ActorSpec(name="fixture-actor", handler_factory=build))
    for scenario in SCENARIOS:
        fixture.cell.ask(scenario, timeout=5.0)
    settled.wait(5.0)
    fixture.cell.ask("noop", timeout=5.0)
    product.outside(fixture)
    fixture.process.stdin.close()
    fixture.process.wait(5.0)
    release.set()
    fixture.alive.join(5.0)
    for executor in fixture.executors:
        executor.shutdown(wait=True)
    for worker in fixture.threads:
        worker.join(5.0)
    fixture.lane.close(1.0)
    host.shutdown(5.0)
    guard.uninstall()
    report = guard.report()
    report["effect_settled"] = settled.is_set()
    out.write_text(json.dumps(report, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
