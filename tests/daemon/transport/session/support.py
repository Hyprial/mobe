"""Fake native session and command rig shared by the transport authority tests."""

from concurrent.futures import Future
from threading import Event, Thread, Timer
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.edge.adapters.transport.transport import session_actor as session
from mobe.kernel import GenerationScheduler


WAIT = 5
FULL = "transport authority closed or overloaded"


class Timers:
    def __init__(self):
        self.started = []
        self.entered = Event()
        self.start_error = None

    def new(self, delay, callback, *, args):
        def start():
            self.started.append((args[0], delay))
            self.entered.set()
            if self.start_error is not None:
                raise self.start_error

        timer = Timer(delay, callback, args=args)
        timer.start = start
        return timer


class Native:
    config = SimpleNamespace(connect=())

    def __init__(self):
        self.sent = []
        self.queries = []
        self.subscriptions = []
        self.reconfigured = []
        self.drains = []
        self.closes = 0

    def put(self, key, payload, *, deadline=None):
        self.sent.append((key, payload))

    def get(self, key, **_kwargs):
        self.queries.append(key)
        return []

    def subscribe(self, key, _callback):
        self.subscriptions.append(key)
        return SimpleNamespace(close=lambda: None)

    def validate_endpoints(self, endpoints):
        pass

    def drain_queries(self):
        self.drains.append("drain")

    def resume_queries(self):
        self.drains.append("resume")

    def reconfigure_connect(self, endpoints):
        self.reconfigured.append(endpoints)

    def close(self):
        self.closes += 1


class Gate:
    def __init__(self):
        self.entered = Event()
        self.release = Event()

    def hold(self):
        self.entered.set()
        assert self.release.wait(2 * WAIT), "test did not release native operation"

    def wait(self):
        assert self.entered.wait(WAIT), "native operation did not enter"


class Rig:
    def __init__(self):
        self.native = Native()
        self.timers = Timers()
        self.scheduler = GenerationScheduler(timer_factory=self.timers.new)
        self.owner: session.TransportSessionAuthority | None = None
        self.gates = []
        self.threads = []
        self.pairs = []

    def open(self, *, timeout=WAIT, **kwargs):
        self.owner = session.TransportSessionAuthority(
            self.native,
            timeout=timeout,
            scheduler=self.scheduler,
            actor_host_fallback=standalone_actor_host_registry,
            **kwargs,
        )
        return self.owner

    def gate(self):
        gate = Gate()
        self.gates.append(gate)
        return gate

    def call(self, fn, *args, **kwargs):
        future = Future()

        def run():
            try:
                future.set_result(fn(*args, **kwargs))
            except BaseException as error:
                future.set_exception(error)

        thread = Thread(target=run)
        self.threads.append(thread)
        thread.start()
        return future

    def admit(self, payload, **kwargs):
        command = session.SessionCommand(uuid4().hex, payload)
        assert self.owner is not None
        pair = command, self.owner._admit(command, **kwargs)
        self.pairs.append(pair)
        return pair

    def wait(self, pair, timeout=WAIT):
        command, reply = pair
        assert self.owner is not None
        return self.owner._wait(command, reply, timeout)

    def fill(self, make, count=256):
        return [self.admit(make(index)) for index in range(count)]

    def wait_all(self, pairs):
        for pair in pairs:
            self.wait(pair)

    def block_queries(self, count):
        gates = [self.gate() for _ in range(4)]
        original = self.native.get

        def get(key, **kwargs):
            if key.startswith("query/") and int(key[6:]) < len(gates):
                gates[int(key[6:])].hold()
            return original(key, **kwargs)

        self.native.get = get
        running = self.fill(query, count)
        for gate in gates:
            gate.wait()
        return running, gates

    def block_sends(self, count):
        gates = [self.gate() for _ in range(4)]
        original = self.native.put

        def put(key, payload, *, deadline=None):
            if key.startswith("send/") and int(key[5:]) < len(gates):
                gates[int(key[5:])].hold()
            return original(key, payload, deadline=deadline)

        self.native.put = put
        running = self.fill(publish, count)
        for gate in gates[:count]:
            gate.wait()
        return running, gates


def query(index):
    return session.Query(f"query/{index}", None, 0.1, False)


def publish(index):
    return session.Publish(f"send/{index}", b"payload")


def control(index):
    return session.Retire(f"unused/{index}")


def until(check):
    deadline = monotonic() + WAIT
    while not check():
        assert monotonic() < deadline, "condition did not become true"
        sleep(0.005)


def release_all(gates):
    for gate in gates:
        gate.release.set()
