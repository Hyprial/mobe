"""In-memory source tree for the static actor turn wait self-tests (audit section 4.1 table)."""

from __future__ import annotations

CELL = '''\
import threading

from mobe.fix import helpers
from mobe.kernel import ActorSpec


class Cell:
    def __init__(self, inject, store, service):
        self.event = threading.Event()
        self.lock = threading.Lock()
        self._inject = inject
        self.store = store
        self.service = service

    def start(self, engine):
        engine.spawn(ActorSpec(name=f"cell-{self.id}", handler_factory=lambda: self._receive))

    def _receive(self, command):
        return command()

    def _dispatch(self, op):
        return op()

    def _state_call(self, name):
        return name

    def direct(self):
        def _op():
            self.event.wait(1.0)
        return self._dispatch(_op)

    def two_helpers(self):
        def _op():
            helpers.outer()
        return self._dispatch(_op)

    def injected(self):
        def _op():
            self._inject()
        return self._dispatch(_op)

    def self_loop(self):
        def _op():
            self._state_call("stage")
        return self._dispatch(_op)

    def decorated(self):
        def _op():
            store = self.store
            store.write("x")
        return self._dispatch(_op)

    def threads(self, worker):
        def _op():
            service = self.service
            service.join("link")
            worker.join()
        return self._dispatch(_op)

    def nonblocking(self):
        def _op():
            self.lock.acquire(blocking=False)
        return self._dispatch(_op)

    def done_future(self, future):
        def _op():
            def completed(done):
                done.result()
            future.add_done_callback(completed)
        return self._dispatch(_op)

    def plain(self):
        def _op():
            return helpers.unrelated_but_called()
        return self._dispatch(_op)
'''

HELPERS = '''\
import threading


def outer():
    return middle()


def middle():
    return _await_reply()


def _await_reply():
    threading.Event().wait(1.0)


def unrelated_but_called():
    return 1


def never_called():
    return 2


def locked(method):
    def wrapper(*args):
        _await_reply()
        return method(*args)
    return wrapper


class Store:
    @locked
    def write(self, path):
        return path


class Service:
    def join(self, link):
        return link
'''

WIRING_MODULE = '''\
from mobe.fix.helpers import _await_reply


def injected_wait():
    _await_reply()
'''

EFFECT_LANE = '''\
import threading


class EffectLane:
    def run(self, job):
        threading.Event().wait(5.0)
        return job()
'''

SOURCES = {
    "src/mobe/fix/__init__.py": "",
    "src/mobe/fix/cell.py": CELL,
    "src/mobe/fix/helpers.py": HELPERS,
    "src/mobe/fix/wiring.py": WIRING_MODULE,
    "src/mobe/fix/effects.py": EFFECT_LANE,
}

HELPER_PATTERNS = ["_await_*", "_state_call"]

WIRING = [
    {"kind": "executor", "target": "mobe.fix.cell:Cell._dispatch"},
    {"kind": "callback", "module": "mobe.fix.cell", "spelling": "self._inject", "target": "mobe.fix.wiring:injected_wait"},
    {"kind": "receiver", "module": "mobe.fix.cell", "spelling": "store", "target": "mobe.fix.helpers:Store"},
    {"kind": "receiver", "module": "mobe.fix.cell", "spelling": "service", "target": "mobe.fix.helpers:Service"},
]

EXPECTED = {
    ("cell-*", "src/mobe/fix/cell.py", "Cell.direct.<locals>._op", "wait"),
    ("cell-*", "src/mobe/fix/cell.py", "Cell.threads.<locals>._op", "join"),
    ("cell-*", "src/mobe/fix/cell.py", "Cell.self_loop.<locals>._op", "helper:_state_call"),
    ("cell-*", "src/mobe/fix/helpers.py", "middle", "helper:_await_*"),
    ("cell-*", "src/mobe/fix/helpers.py", "locked.<locals>.wrapper", "helper:_await_*"),
    ("cell-*", "src/mobe/fix/wiring.py", "injected_wait", "helper:_await_*"),
}


def ledger(sites=(), helpers=None, wiring=None) -> dict:
    """Return a valid ledger around the fixture lists."""

    return {
        "version": 1,
        "policy": "fixture ledger",
        "helpers": [{"pattern": p, "reason": "fixture helper reason"} for p in (helpers or HELPER_PATTERNS)],
        "wiring": [{**row, "reason": "fixture wiring reason"} for row in (wiring or WIRING)],
        "sites": [dict(site) for site in sites],
    }


def ast_row(key, count=1, **extra) -> dict:
    actor, path, function, primitive = key
    return {"source": "ast", "actor": actor, "path": path, "function": function, "primitive": primitive,
            "bounded": None, "count": count, "reason": "fixture site reason", "override": None, **extra}
