"""Every native actor engine a test module opens must be shut down by its end (#1761).

Decision (2026-12-21, #1761): the guard counts engines opened and not shut
down, never threads, so the verdict does not depend on the host's core count,
thread names or platform.  An engine's timer thread owns a strong reference to
the engine, so dropping the Python object ends nothing: only a ``shutdown``
that returned true counts as closed.

Decision: the unit is the test module, because module-scoped fixtures may own
an engine across tests.  The check runs after the last teardown of the module
in this worker, when every function, class and module fixture has finished.

Decision (2026-12-22, #1923): an engine keeps the result of its first
``shutdown``, so a second call cannot repair one that ran out of time.  The
guard's own first call for a module host therefore waits ``CLOSE_SECONDS``: 2
seconds failed a module on a busy machine.  A host that needs longer is stuck
and fails the module; the hosts after it get only ``LEFTOVER_SECONDS``.

Decision (2026-12-22, #1923): the time of that close is always reported, in the
terminal summary and as the ``engine_close`` property of the module's last test.
It
travels on the test report because xdist drops what a worker prints.

Decision (2026-12-22, #1936, #1923): the limit passed to ``shutdown`` is only a
request; a host that waits for a lock first never reads it. A daemon watcher
writes bounded, anonymous Python thread reports after ``SLOW_SECONDS`` and
``SECOND_LOOK_SECONDS``. The C timer writes up to 100 threads and exits after
``TOTAL_SECONDS`` even if a native call keeps the interpreter lock. Both use a
copy of original stderr, outside pytest capture. A blocked Python write can
outlive the guard and suppress new Python reports until it finishes. As on dev,
the C timer writes before exiting and can still block on an already full
stderr pipe. The guard takes the process-wide timer
after the Windows suite watchdog releases it. A close that returns
``LATE_SECONDS`` after its limit fails the module even if it succeeded.

Decision (2026-12-22, #1761): a shutdown that a product finalizer runs
(``release_off_turn``) is not a close by the owner.  It happens only if the
owner is garbage collected before the count, so accepting it made one unclosed
fixture pass or fail with the order of the tests.  Such an engine is reported
like one that was never shut down, whenever the collector ran.  A host the
module owns (``own_for_module``) has an owner, so an early close by a finalizer
is only early.  Such a host stays listed until the guard has closed it: a
finalizer thread may be closing it at that moment, and was reported as a leak
when the list was emptied first (#1923).

Decision: a host from ``tests.support.actor_hosts.new_actor_host`` belongs to
the module (``own_for_module``) and is closed before the count, because its
callers only lend it.  Engines opened any other way, including by product code
under test, have no such owner and are counted.

Decision: leftovers are shut down after they are reported.  One leaking module
then costs its own verdict and not the rest of a long pytest process.  This is
damage control, not a fix: an unlisted module still fails.

Decision: ``scripts/ci/engine-leaks-baseline.json`` lists the modules that still
leaked when the guard was added, with their counts.  A listed module fails
above its count, and it fails when it is clean, so that its row is deleted with
the fix.  Clean is judged only when every test of the file ran and passed in
this process: a selection, a skip or a split over workers proves nothing.
``scripts/ci/check_engine_leaks.py`` lets the list only shrink.
A test that copies ``tests/`` without ``scripts/`` has no list: nothing is allowed.

``MOBE_ENGINE_GUARD_REPORT=<file>`` appends one JSON line per leaking module
instead of failing, to measure before a row is changed.
"""

from __future__ import annotations

import errno
import faulthandler
import json
import os
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from tests.support.engine_guard.threads import describe_threads

ROOT = Path(__file__).resolve().parents[3]
KNOWN_LEAKS = ROOT / "scripts" / "ci" / "engine-leaks-baseline.json"
CLOSE_SECONDS = 30.0
SLOW_SECONDS = 2.0
LEFTOVER_SECONDS = 2.0
LATE_SECONDS = 5.0
SECOND_LOOK_SECONDS = 25.0
TOTAL_SECONDS = 60.0
CLOSE_PROPERTY = "engine_close"
DEPTH = int(os.environ.get("MOBE_ENGINE_GUARD_DEPTH", "6"))
PLUMBING = (
    "/core/engine/",
    "/core/app/actor_custody/",
    "/core/app/composition/actors/",
    "/core/runtime/ports/actor_custody/",
    "/replicated_spaces/composition/vocabulary.py",
    "/.venv/",
)
FINALIZER = "/core/engine/off_turn_release/"


_MODULE_HOSTS: list[Any] = []
_WATCHER_LOCK = threading.Lock()
_active_watcher: threading.Thread | None = None


def own_for_module(host: Any) -> Any:
    _MODULE_HOSTS.append(host)
    return host


class _StallWatch:
    """Sample a slow close without waiting indefinitely for its output.

    The watcher owns its output descriptor once it starts sampling. It can
    finish a blocked write after pytest has closed or reused the guard's fd.
    """

    def __init__(self, stderr: int, module: str) -> None:
        self._stderr, self._module = stderr, module
        self._closed = threading.Event()
        self._descriptor_lock = threading.Lock()
        self._watcher = threading.Thread(target=self._watch, name="engine-guard-watch", daemon=True)

    def __enter__(self) -> None:
        self._closing = threading.get_ident()
        self._started = time.monotonic()
        faulthandler.dump_traceback_later(TOTAL_SECONDS, exit=True, file=self._stderr)
        try:
            self._start_watcher()
        except BaseException:
            self._stop()
            raise

    def __exit__(self, *_exc: object) -> None:
        self._stop()
        if self._watcher.ident is not None:
            self._watcher.join(timeout=0.1)

    def _start_watcher(self) -> None:
        global _active_watcher
        with _WATCHER_LOCK:
            if _active_watcher is not None and _active_watcher.is_alive():
                return
            _active_watcher = self._watcher
            self._watcher.start()

    def _stop(self) -> None:
        with self._descriptor_lock:
            self._closed.set()
        faulthandler.cancel_dump_traceback_later()

    def _wait_for(self, look: float) -> bool:
        return self._closed.wait(max(0.0, self._started + look - time.monotonic()))

    def _watch(self) -> None:
        if self._wait_for(SLOW_SECONDS):
            return
        try:
            with self._descriptor_lock:
                if self._closed.is_set():
                    return
                stderr = os.dup(self._stderr)
            try:
                self._report(stderr)
                if not self._wait_for(SECOND_LOOK_SECONDS):
                    self._report(stderr)
            finally:
                os.close(stderr)
        except OSError as error:
            if error.errno not in {errno.EPIPE, errno.EBADF}:
                raise

    def _report(self, stderr: int) -> None:
        header = (
            f"engine guard: {self._module} is still closing its engines after"
            f" {time.monotonic() - self._started:.1f} s; this process exits"
            f" {TOTAL_SECONDS:g} s after the close began; "
        )
        try:
            data = describe_threads(self._closing, header)
        except Exception as error:
            data = f"engine guard: thread report failed ({type(error).__name__})\n".encode(errors="replace")
        while data and not self._closed.is_set():
            data = data[os.write(stderr, data) :]


def _close_module_hosts() -> dict[str, Any] | None:
    """Close the hosts the module owns; say how long the slowest took."""

    hosts = _MODULE_HOSTS[:]
    if not hosts:
        return None
    limit, longest, late = CLOSE_SECONDS, 0.0, 0
    try:
        for host in reversed(hosts):
            started = time.monotonic()
            done = host.shutdown(limit)
            seconds = time.monotonic() - started
            longest = max(longest, seconds)
            late += seconds > limit + LATE_SECONDS
            if not done:
                limit = LEFTOVER_SECONDS
    finally:
        del _MODULE_HOSTS[: len(hosts)]
    return {"hosts": len(hosts), "seconds": round(longest, 3), "slow": longest > SLOW_SECONDS, "late": late}


def _only_finalizer() -> bool:
    """The running shutdown comes from a finalizer, and no module host owns it."""

    frame = sys._getframe(2)
    while frame is not None:
        if FINALIZER in Path(frame.f_code.co_filename).as_posix():
            return True
        caller = frame.f_locals.get("self")
        if any(caller is host for host in _MODULE_HOSTS):
            return False
        frame = frame.f_back
    return False


def known_leaks(path: Path = KNOWN_LEAKS) -> dict[str, int]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))["modules"]


def _origin() -> str:
    frame = sys._getframe(2)
    found: list[str] = []
    while frame is not None and len(found) < DEPTH:
        path = Path(frame.f_code.co_filename)
        if path.is_relative_to(ROOT) and not any(part in path.as_posix() for part in PLUMBING):
            found.append(f"{path.relative_to(ROOT).as_posix()}:{frame.f_lineno}")
        frame = frame.f_back
    return f"{' <- '.join(found) or 'unknown caller'} [thread {threading.current_thread().name}]"


class EngineLedger:
    """Engines opened and not yet shut down, with the code that opened each."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: dict[int, tuple[object, str]] = {}
        self._asked: set[int] = set()
        self._dropped: list[tuple[object, str]] = []

    def opened(self, engine: object, origin: str) -> None:
        with self._lock:
            self._open[id(engine)] = (engine, origin)

    def closed(self, engine: object) -> None:
        with self._lock:
            self._open.pop(id(engine), None)
            self._asked.discard(id(engine))

    def dropped(self, engine: object) -> None:
        with self._lock:
            entry = self._open.pop(id(engine), None)
            if entry is not None and id(engine) not in self._asked:
                self._dropped.append((None, entry[1] + " (closed only by its finalizer)"))
            self._asked.discard(id(engine))

    def asked(self, engine: object) -> None:
        with self._lock:
            self._asked.add(id(engine))

    def take(self) -> list[tuple[object, str]]:
        """Close what is still open; return what its owner never closed."""

        with self._lock:
            left = list(self._open.values())
            asked = set(self._asked)
            leaked, self._dropped = self._dropped, []
        for engine, origin in left:
            done = engine.shutdown(LEFTOVER_SECONDS)
            if id(engine) not in asked or not done:
                leaked.append((engine, origin))
        with self._lock:
            for engine, _ in left:
                self._open.pop(id(engine), None)
                self._asked.discard(id(engine))
        return leaked

    def watch(self, engine_type: type) -> None:
        create, stop = engine_type.__init__, engine_type.shutdown

        def __init__(engine, *args, **kwargs):
            create(engine, *args, **kwargs)
            self.opened(engine, _origin())

        def shutdown(engine, *args, **kwargs):
            finalizer = _only_finalizer()
            if not finalizer:
                self.asked(engine)
            done = stop(engine, *args, **kwargs)
            if done:
                (self.dropped if finalizer else self.closed)(engine)
            return done

        engine_type.__init__, engine_type.shutdown = __init__, shutdown


def _module(item) -> str:
    return item.nodeid.split("::", 1)[0]


class EngineGuard:
    def __init__(self, ledger: EngineLedger, allowed: dict[str, int]) -> None:
        self._ledger = ledger
        self._stderr = os.dup(sys.__stderr__.fileno())
        self._allowed = allowed
        self._passed: Counter[str] = Counter()
        self._left: Counter[str] = Counter()
        self._deselected: set[str] = set()
        self._closes: list[tuple[str, dict[str, Any]]] = []

    def pytest_unconfigure(self) -> None:
        os.close(self._stderr)

    def pytest_runtest_logreport(self, report) -> None:
        if report.when == "teardown":
            module = report.nodeid.split("::", 1)[0]
            self._closes += [
                (module, json.loads(value))
                for name, value in report.user_properties
                if name == CLOSE_PROPERTY
            ]

    def pytest_terminal_summary(self, terminalreporter) -> None:
        if not self._closes:
            return
        module, slowest = max(self._closes, key=lambda entry: entry[1]["seconds"])
        terminalreporter.write_line(
            f"engine guard: closed the hosts of {len(self._closes)} module(s);"
            f" slowest close {slowest['seconds']:.3f} s in {module}"
        )
        for module, close in self._closes:
            if close["slow"]:
                terminalreporter.write_line(
                    f"WARNING: {module} took {close['seconds']:.3f} s to close an actor engine"
                    f" (slow above {SLOW_SECONDS:g} s, failed above {CLOSE_SECONDS:g} s);"
                    " its threads are on stderr after 'is still closing its engines'"
                )

    def pytest_deselected(self, items) -> None:
        self._deselected.update(_module(item) for item in items)

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item, call):
        report = yield
        if report.when == "call" and report.passed and not hasattr(report, "wasxfail"):
            self._passed[_module(item)] += 1
        return report

    def _ran_whole(self, item, module: str) -> bool:
        collected = sum(1 for other in item.session.items if _module(other) == module)
        selected = any("::" in str(argument) for argument in item.config.args)
        return not selected and module not in self._deselected and self._passed[module] == collected

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_teardown(self, item, nextitem):
        try:
            return (yield)
        finally:
            if nextitem is None or nextitem.path != item.path:
                self._settle(item)

    def _settle(self, item) -> None:
        module = _module(item)
        with _StallWatch(self._stderr, module):
            close = _close_module_hosts()
            left = self._ledger.take()
        if close is not None:
            item.user_properties.append((CLOSE_PROPERTY, json.dumps(close)))
        self._left[module] += len(left)
        report = os.environ.get("MOBE_ENGINE_GUARD_REPORT")
        if report and left:
            with open(report, "a", encoding="utf-8") as stream:
                stream.write(json.dumps({"module": module, "origins": [o for _, o in left]}) + "\n")
        if report:
            return
        if close is not None and close["late"]:
            pytest.fail(
                f"{module}: {close['late']} module host(s) returned from shutdown long after"
                f" the limit; the slowest took {close['seconds']:.3f} s (limit {CLOSE_SECONDS:g} s)",
                pytrace=False,
            )
        allowance = self._allowed.get(module, 0)
        if allowance and not self._left[module] and self._ran_whole(item, module):
            pytest.fail(
                f"{module} is listed with {allowance} actor engine(s) but leaves none:"
                f" delete its row in {KNOWN_LEAKS.relative_to(ROOT).as_posix()}.",
                pytrace=False,
            )
        if len(left) <= allowance:
            return
        lines = "\n".join(f"  opened at {origin}" for _, origin in left)
        if close is not None:
            lines += f"\n  slowest close of a module host: {close['seconds']:.3f} s (limit {CLOSE_SECONDS:g} s)"
        pytest.fail(
            f"{module} left {len(left)} actor engine(s) without a successful shutdown"
            f" (allowed: {allowance}):\n{lines}\n"
            "Close the owner in its fixture, or borrow the host of the application under test.",
            pytrace=False,
        )


def configure(config, allowed: dict[str, int] | None = None) -> None:
    from mobe.core.engine.backends.abi import AbiEngine

    ledger = EngineLedger()
    ledger.watch(AbiEngine)
    config.pluginmanager.register(EngineGuard(ledger, known_leaks() if allowed is None else allowed), "actor-engine-guard")
