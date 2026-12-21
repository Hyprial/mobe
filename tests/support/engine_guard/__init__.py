"""Every native actor engine a test module opens must be shut down by its end (#1761).

Decision (2026-12-21, #1761): the guard counts engines opened and not shut
down, never threads, so the verdict does not depend on the host's core count,
thread names or platform.  An engine's timer thread owns a strong reference to
the engine, so dropping the Python object ends nothing: only a ``shutdown``
that returned true counts as closed.

Decision: the unit is the test module, because module-scoped fixtures may own
an engine across tests.  The check runs after the last teardown of the module
in this worker, when every function, class and module fixture has finished.

Decision: an owner that called ``shutdown`` with a short limit and ran out of
time did close its engine.  Such a call is given ``CLOSE_SECONDS`` more before
the count, so the verdict does not depend on the load of the machine.

Decision: a host from ``tests.support.actor_hosts.new_actor_host`` belongs to
the module (``own_for_module``) and is closed before the count, because its
callers only lend it.  Engines opened any other way, including by product code
under test, have no such owner and are counted.

Decision: leftovers are shut down after they are reported.  One leaking module
then costs its own verdict and not the rest of a long pytest process.  This is
damage control, not a fix: an unlisted module still fails.

Decision: ``scripts/ci/engine-leaks-baseline.json`` lists the modules that still
leaked when the guard was added, with their counts.  A listed module fails only
above its count.  ``scripts/ci/check_engine_leaks.py`` lets the list only shrink.
A test that copies ``tests/`` without ``scripts/`` has no list: nothing is allowed.

``MOBE_ENGINE_GUARD_REPORT=<file>`` appends one JSON line per leaking module
instead of failing, to measure before a row is changed.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
KNOWN_LEAKS = ROOT / "scripts" / "ci" / "engine-leaks-baseline.json"
CLOSE_SECONDS = 2.0
DEPTH = int(os.environ.get("MOBE_ENGINE_GUARD_DEPTH", "6"))
PLUMBING = (
    "/core/engine/",
    "/core/app/actor_custody/",
    "/core/app/composition/actors/",
    "/core/runtime/ports/actor_custody/",
    "/replicated_spaces/composition/vocabulary.py",
    "/.venv/",
)


_MODULE_HOSTS: list[Any] = []


def own_for_module(host: Any) -> Any:
    _MODULE_HOSTS.append(host)
    return host


def _close_module_hosts() -> None:
    hosts = _MODULE_HOSTS[:]
    _MODULE_HOSTS.clear()
    for host in reversed(hosts):
        host.shutdown(CLOSE_SECONDS)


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

    def opened(self, engine: object, origin: str) -> None:
        with self._lock:
            self._open[id(engine)] = (engine, origin)

    def closed(self, engine: object) -> None:
        with self._lock:
            self._open.pop(id(engine), None)
            self._asked.discard(id(engine))

    def asked(self, engine: object) -> None:
        with self._lock:
            self._asked.add(id(engine))

    def take(self) -> list[tuple[object, str]]:
        """Close what is still open; return what its owner never closed."""

        with self._lock:
            left = list(self._open.values())
            asked = set(self._asked)
        leaked = []
        for engine, origin in left:
            done = engine.shutdown(CLOSE_SECONDS)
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
            self.asked(engine)
            done = stop(engine, *args, **kwargs)
            if done:
                self.closed(engine)
            return done

        engine_type.__init__, engine_type.shutdown = __init__, shutdown


class EngineGuard:
    def __init__(self, ledger: EngineLedger, allowed: dict[str, int]) -> None:
        self._ledger = ledger
        self._allowed = allowed

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_teardown(self, item, nextitem):
        try:
            return (yield)
        finally:
            if nextitem is None or nextitem.path != item.path:
                self._settle(item)

    def _settle(self, item) -> None:
        _close_module_hosts()
        left = self._ledger.take()
        if not left:
            return
        module = item.nodeid.split("::", 1)[0]
        report = os.environ.get("MOBE_ENGINE_GUARD_REPORT")
        if report:
            with open(report, "a", encoding="utf-8") as stream:
                stream.write(json.dumps({"module": module, "origins": [o for _, o in left]}) + "\n")
            return
        allowance = self._allowed.get(module, 0)
        if len(left) <= allowance:
            return
        lines = "\n".join(f"  opened at {origin}" for _, origin in left)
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
