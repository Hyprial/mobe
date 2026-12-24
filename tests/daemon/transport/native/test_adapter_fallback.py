"""Both transport implementations honor the same native adapter contract."""

from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.transport.transport.api import TransportSample
from mobe.core.edge.adapters.transport.transport.native import python_impl
from mobe.core.edge.adapters.transport.transport.native.adapter import RustTransport
from mobe.core.edge.adapters.transport.transport.native.selection import (
    build_native_transport,
)
from mobe.core.runtime.ports import TransportConfigInvalid, TransportTimeout


@dataclass
class Registration:
    closed: bool = False

    def close(self):
        self.closed = True


class PythonSession:
    def __init__(self, config, *, event_sink=None, actor_host=None):
        self._config = config
        self.callback = None
        self.registration = Registration()
        self.closed = 0

    def subscribe(self, key, callback):
        self.callback = callback
        return self.registration

    def get(self, key, **kwargs):
        return [TransportSample(key, b"reply")]

    def get_liveliness(self, key, **kwargs):
        return [TransportSample(key, b"live", "liveliness")]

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
        self.query_control = []
        self.handler_running = False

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

    def put(self, key, payload, **options):
        self.sent = (key, payload, options)

    def get(self, key, payload, timeout, all_replies):
        return ([(key, b"reply", "put", 99)], [])

    def get_liveliness(self, key, timeout):
        return [(key, b"live", "liveliness", 99)]

    def close(self, deadline=None):
        self.closed += 1

    def reconfigure_connect(self, endpoints):
        self.connect = tuple(endpoints)

    def validate_endpoints(self, endpoints):
        if "refused" in endpoints:
            raise RustModule.TransportConfigInvalid("not a zenoh endpoint")
        self.query_control.append(("validate", endpoints))

    def drain_queries(self):
        self.query_control.append("drain")
        if self.handler_running:
            raise RustModule.TransportTimeout("native query effects did not drain before rebuild")

    def resume_queries(self):
        self.query_control.append("resume")


class RustModule:
    TRANSPORT_ABI_VERSION = 1
    ZENOH_VERSION = "compiled-zenoh-version"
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
def native(request, monkeypatch, default_runtime_tuning):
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
        runtime_tuning=lambda: default_runtime_tuning,
    )
    if request.param == "python":
        for method in ("__init__", "subscribe", "get", "get_liveliness", "close"):
            monkeypatch.setattr(python_impl.ZenohTransport, method, vars(PythonSession)[method])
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
        native.callback(TransportSample("demo/key", b"payload"))

    assert seen[0].generation == 17
    registration.close()
    native.close(deadline=1.0)


def test_rust_callback_passes_binding_generation():
    seen = []
    callback = RustTransport._callback(seen.append, 17)

    callback(("demo/key", b"payload", "put", 99))

    assert seen[0].generation == 99


def test_queries_and_close_share_contract(native):
    assert native.get("demo/key")[0].payload == b"reply"
    assert native.get_liveliness("demo/live")[0].kind == "liveliness"

    native.close(deadline=1.0)


def test_rust_put_hands_the_end_time_to_the_binding_only_when_given(native):
    if native.implementation != "rust":
        pytest.skip("the Python transport keeps the end time itself")

    native.put("demo/key", b"plain")
    assert native._native.sent == ("demo/key", b"plain", {})

    native.put("demo/key", b"bounded", deadline=12.5)
    assert native._native.sent == ("demo/key", b"bounded", {"deadline": 12.5})


def test_rust_query_control_reaches_the_binding_and_maps_its_errors(native):
    if native.implementation != "rust":
        pytest.skip("the Python transport has no binding")

    native.validate_endpoints(("tcp/127.0.0.1:3",))
    native.drain_queries()
    native.resume_queries()
    assert native._native.query_control == [("validate", ["tcp/127.0.0.1:3"]), "drain", "resume"]
    assert native.config.connect == ("tcp/127.0.0.1:2",)

    with pytest.raises(TransportConfigInvalid, match="not a zenoh endpoint"):
        native.validate_endpoints(("refused",))
    native._native.handler_running = True
    with pytest.raises(TransportTimeout, match="did not drain before rebuild"):
        native.drain_queries()


def test_rust_error_mapping_preserves_close_notes():
    error = RustModule.TransportNativeError("new failed")
    error.add_note("old close also failed: Native: old close failed")

    mapped = RustTransport._map_error(error)

    assert str(mapped) == "new failed"
    assert mapped.__notes__ == ["old close also failed: Native: old close failed"]
