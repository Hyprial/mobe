"""Both transport implementations honor the same native adapter contract."""

from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.transport.transport.api import TransportSample
from mobe.core.edge.adapters.transport.transport.native.selection import (
    build_native_transport,
)


@dataclass
class Registration:
    closed: bool = False

    def close(self):
        self.closed = True


class PythonSession:
    def __init__(self, config):
        self.config = config
        self.callback = None
        self.registration = Registration()
        self.closed = 0

    def subscribe(self, key, callback):
        self.callback = callback
        return self.registration

    def observe_liveliness(self, key, callback, *, history=True):
        self.callback = callback
        return self.registration

    def declare_queryable(self, key, handler):
        return self.registration

    def declare_query_handler(self, key, handler):
        return self.registration

    def declare_liveliness(self, key):
        return self.registration

    def put(self, key, payload):
        return None

    def get(self, key, **kwargs):
        return [TransportSample(key, b"reply")]

    def query(self, key, payload, **kwargs):
        return [TransportSample(key, payload)]

    def get_liveliness(self, key, **kwargs):
        return [TransportSample(key, b"live", "liveliness")]

    def session_health(self):
        return {"state": "open"}

    def set_endpoint_peers(self, peers):
        self.peers = dict(peers)

    def link_diagnostic_counters(self):
        return {}

    def reconfigure_connect(self, endpoints):
        self.config = self.config.__class__(
            **{**self.config.__dict__, "connect": tuple(endpoints)}
        )

    def close(self):
        self.closed += 1


class RustBinding:
    def __init__(self, **kwargs):
        self.listen = tuple(kwargs["listen"])
        self.connect = tuple(kwargs["connect"])
        self.callback = None
        self.callback_generation = None
        self.closed = 0
        self.event_sink = None

    def set_event_sink(self, event_sink):
        self.event_sink = event_sink

    def session_health(self):
        return {"state": "open"}

    def set_endpoint_peers(self, peers):
        self.peers = dict(peers)

    def link_diagnostic_counters(self):
        return {}

    def subscribe(self, key, callback, generation):
        self.callback = callback
        self.callback_generation = generation
        return Registration()

    def emit(self, key, payload):
        self.callback((key, payload, "put", self.callback_generation))

    def observe_liveliness(self, key, callback, history, generation):
        self.callback = callback
        return Registration()

    def declare_queryable(self, key, handler, generation):
        return Registration()

    def declare_query_handler(self, key, handler, generation):
        return Registration()

    def declare_liveliness(self, key, generation):
        return Registration()

    def put(self, key, payload):
        return None

    def get(self, key, payload, timeout, all_replies):
        return ([(key, b"reply", "put", 99)], [])

    def get_liveliness(self, key, timeout):
        return [(key, b"live", "liveliness", 99)]

    def close(self, deadline=None):
        self.closed += 1

    def reconfigure_connect(self, endpoints):
        self.connect = tuple(endpoints)


class RustModule:
    TRANSPORT_ABI_VERSION = 1
    Transport = RustBinding

    class TransportClosed(RuntimeError):
        pass

    class TransportTimeout(TimeoutError):
        pass

    class TransportOverloaded(RuntimeError):
        pass

    class TransportKeyRejected(ValueError):
        pass

    class TransportConfigInvalid(ValueError):
        pass

    class TransportNativeError(RuntimeError):
        pass


@pytest.fixture(params=["python", "rust"])
def native(request, monkeypatch):
    config = SimpleNamespace(
        listen=("tcp/127.0.0.1:1",),
        connect=("tcp/127.0.0.1:2",),
        mode="peer",
        lease_ms=30000,
        keep_alive=4,
        connect_retry_initial_ms=500,
        connect_retry_max_ms=8000,
        connect_retry_multiplier=2.0,
        multicast_scouting=False,
        gossip_scouting=False,
        shared_memory=False,
    )
    if request.param == "python":
        monkeypatch.setattr(
            "mobe.core.edge.adapters.transport.transport.native.python_impl.ZenohTransport",
            PythonSession,
        )
        return build_native_transport(config, implementation="python")
    return build_native_transport(config, implementation="rust", rust_module=RustModule)


def test_declarations_preserve_authority_generation(native):
    seen = []
    registration = native.subscribe(
        "demo/**", lambda sample: seen.append(sample), generation=17
    )

    if native.implementation == "rust":
        native._native.emit("demo/key", b"payload")
    else:
        native._native.callback(TransportSample("demo/key", b"payload"))

    assert seen[0].generation == 17
    registration.close()
    native.close(deadline=1.0)


def test_rust_callback_passes_binding_generation():
    from mobe.core.edge.adapters.transport.transport.native.adapter import RustTransport

    seen = []
    callback = RustTransport._callback(seen.append, 17)

    callback(("demo/key", b"payload", "put", 99))

    assert seen[0].generation == 99


def test_queries_and_close_share_contract(native):
    assert native.get("demo/key")[0].payload == b"reply"
    assert native.get_liveliness("demo/live")[0].kind == "liveliness"

    native.close(deadline=1.0)
