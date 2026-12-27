"""The application handoff from opening a transport session."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.wiring import transport as transport_wiring
from mobe.core.app.composition import tailnet as tailnet_startup
from mobe.core.edge.services import tailnet as tailnet_settings
from mobe.core.runtime.ports import TransportSettings
from mobe.kernel import DaemonStartupPhase

_LISTEN = "tcp/127.0.0.1:41001"
_REBOUND_LISTEN = "tcp/127.0.0.1:41002"
_PEER = "tcp/127.0.0.1:41003"
_REBOUND_PEER = "tcp/127.0.0.1:41004"
_DERIVED_UNAVAILABLE = "zenoh.listen.derived_unavailable"
_LISTEN_ABSENT = "zenoh.listen.absent"
_ENDPOINTS_UNSET = "zenoh.endpoints.unset"


class _ActorHosts:
    def __init__(self):
        self.transport_host = object()

    def host_for(self, name: str) -> object:
        assert name == "zenoh-transport"
        return self.transport_host


class _AutomaticForwarding:
    def environment(self, target: str) -> dict[str, str]:
        return {"MOBE_FORWARDING_INBOUND_TARGET": target}


class _Session:
    def __init__(self, events):
        self.events = events
        self.effective_config: TransportSettings | None = None
        self.config_reads = 0

    @property
    def config(self) -> TransportSettings:
        assert self.effective_config is not None, "unexpected session config read"
        self.config_reads += 1
        return self.effective_config

    def set_endpoint_peers(self, peers: dict[str, str]) -> None:
        assert isinstance(peers, dict)
        self.events.append(("peers", dict(peers)))


class _StartupProbe:
    def __init__(self, home: Path):
        self.mobe_home = home
        self._listen: tuple[str, ...] = ()
        self.zenoh_connect: tuple[str, ...] = ()
        self.network_isolated = True
        self._startup_network = {"listenDerived": False, "discoveryConsulted": False}
        self._forwarding_automatic: _AutomaticForwarding | None = None
        self._forwarding_environment: dict[str, str] = {}
        self._forwarding_effective: tuple[str, ...] = ()
        self._connect_discovered: tuple[str, ...] = ()
        self._actor_hosts = _ActorHosts()
        self.derived_listen: str | None = None
        self.backend: object | None = None
        self.rebound_backend: object | None = None
        self.events: list[tuple[str, object]] = []
        self.phases: list[DaemonStartupPhase] = []
        self.logs: list[tuple[str, str, str, dict[str, object]]] = []
        self.open_calls: list[tuple[TransportSettings, tuple[str, ...], str | None, object]] = []
        self.session = _Session(self.events)
        self.effective_forwarding: tuple[str, ...] = ()
        self.derived_error: str | None = None
        self.open_error: Exception | None = None

    @property
    def zenoh_listen(self) -> tuple[str, ...]:
        return self._listen

    @zenoh_listen.setter
    def zenoh_listen(self, listen: tuple[str, ...]) -> None:
        self._listen = listen
        self.events.append(("listen", listen))

    def _derive_listen_endpoint(self) -> str | None:
        self.events.append(("derive_listen", None))
        return self.derived_listen

    def _discover_peer_endpoints(self) -> tuple[str, ...]:
        self.events.append(("discover_peers", None))
        return self._connect_discovered

    def _gossip_for_startup(self) -> bool:
        self.events.append(("gossip_for_startup", None))
        return False

    def _forwarding_backend(self) -> object | None:
        self.events.append(("read_backend", None))
        return self.backend

    def _rebind_forwarding_endpoint(self, listener: str) -> None:
        self.events.append(("rebind", listener))
        self.backend = self.rebound_backend

    def _log(self, level: str, component: str, event: str, **fields: object) -> None:
        self.logs.append((level, component, event, fields))

    def _startup_step(self, operation, phase: DaemonStartupPhase):
        self.phases.append(phase)
        return operation()

    def open_transport(
        self, config, forwarding_listen, *, derived_listen, event_sink, actor_host,
    ):
        self.open_calls.append((config, forwarding_listen, derived_listen, actor_host))
        self.events.append(("open", None))
        if self.open_error is not None:
            raise self.open_error
        return self.session, self.effective_forwarding, self.derived_error

    def assert_opened_once(self, *, listen, connect=(), forwarding=(), derived=None) -> None:
        assert len(self.open_calls) == 1
        config, requested_forwarding, requested_derived, host = self.open_calls[0]
        assert isinstance(config, TransportSettings)
        assert config.listen == listen
        assert config.connect == connect
        assert requested_forwarding == forwarding
        assert requested_derived == derived
        assert host is self._actor_hosts.transport_host

    def listen_diagnostics(self):
        return [
            (level, component, event, fields)
            for level, component, event, fields in self.logs
            if event in {_DERIVED_UNAVAILABLE, _LISTEN_ABSENT, _ENDPOINTS_UNSET}
        ]


@pytest.fixture
def probe(tmp_path, monkeypatch):
    for name in (
        "MOBE_ZENOH_LISTEN_SOURCE",
        "MOBE_ZENOH_CONNECT_SOURCE",
        "MOBE_ZENOH_LEASE_MS",
        "MOBE_ZENOH_KEEP_ALIVE",
        "MOBE_ZENOH_CONNECT_RETRY_INITIAL_MS",
        "MOBE_ZENOH_CONNECT_RETRY_MAX_MS",
        "MOBE_ZENOH_CONNECT_RETRY_MULTIPLIER",
        "MOBE_ZENOH_LOCK_WAIT_SECONDS",
        "MOBE_ZENOH_PUT_SLOW_SECONDS",
        "MOBE_ZENOH_CALLBACK_QUEUE_CAPACITY",
        "MOBE_ZENOH_QUERY_QUEUE_CAPACITY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
    app = _StartupProbe(tmp_path)
    monkeypatch.setattr(transport_wiring, "_open_transport", app.open_transport)
    return app


@pytest.fixture
def automatic_probe(probe, monkeypatch):
    probe.network_isolated = False
    probe._forwarding_automatic = _AutomaticForwarding()
    monkeypatch.setattr(tailnet_settings, "private_inbound", lambda _home: "tcp:127.0.0.1:41001")

    def start_before_transport(app, *, listen, connect):
        assert app is probe
        probe.events.append(("start_forwarding", (listen, connect)))

    monkeypatch.setattr(tailnet_startup, "start_before_transport", start_before_transport)
    return probe


def test_explicit_listener_is_retained_without_reading_session_config(probe):
    requested = (_LISTEN,)
    probe.zenoh_listen = requested

    session, forwarding = DaemonApplication._startup_open_transport(probe)

    assert session is probe.session
    assert forwarding == ()
    assert probe.zenoh_listen == requested
    assert probe.session.config_reads == 0
    assert not any(event == "rebind" for event, _ in probe.events)
    assert not probe.listen_diagnostics()
    probe.assert_opened_once(listen=requested)


@pytest.mark.parametrize(
    ("backend", "reports_peers"),
    [
        pytest.param(SimpleNamespace(), False, id="missing-last-poll"),
        pytest.param(SimpleNamespace(last_poll=[]), False, id="non-dict-last-poll"),
        pytest.param(SimpleNamespace(last_poll={}), False, id="missing-peers"),
        pytest.param(SimpleNamespace(last_poll={"peers": []}), False, id="non-dict-peers"),
        pytest.param(SimpleNamespace(last_poll={"peers": {}}), True, id="empty-peers"),
        pytest.param(
            SimpleNamespace(last_poll={"peers": {"peer-one": _PEER}}), True, id="mapped-peers",
        ),
    ],
)
def test_only_dictionary_peer_mappings_are_handed_to_the_session(probe, backend, reports_peers):
    probe.zenoh_listen = (_LISTEN,)
    probe.backend = backend
    expected_peers = dict(backend.last_poll["peers"]) if reports_peers else None

    DaemonApplication._startup_open_transport(probe)

    peer_updates = [value for event, value in probe.events if event == "peers"]
    if expected_peers is None:
        assert peer_updates == []
    else:
        assert peer_updates == [expected_peers]
        assert backend.last_poll["peers"] == expected_peers, "poll mapping changed in place"


@pytest.mark.parametrize(
    "effective_listener", [_REBOUND_LISTEN, _LISTEN], ids=["re-picked-port", "same-port"],
)
def test_forwarding_uses_the_opened_listener_and_current_peer_mapping(
    automatic_probe, effective_listener,
):
    probe = automatic_probe
    requested = (_LISTEN,)
    effective = (effective_listener,)
    original_peers = {"peer-one": _PEER}
    rebound_peers = {"peer-one": _REBOUND_PEER}
    expected_original = dict(original_peers)
    expected_rebound = dict(rebound_peers)
    probe.backend = SimpleNamespace(last_poll={"peers": original_peers})
    probe.rebound_backend = SimpleNamespace(last_poll={"peers": rebound_peers})
    probe.effective_forwarding = effective
    probe.session.effective_config = TransportSettings(listen=effective)

    session, forwarding = DaemonApplication._startup_open_transport(probe)

    assert session is probe.session
    assert forwarding == effective
    assert probe.zenoh_listen == effective
    assert probe.session.config_reads > 0
    probe.assert_opened_once(listen=requested, forwarding=requested)
    handoff = [
        record for record in probe.events
        if record[0] in {"start_forwarding", "open", "rebind", "peers"}
    ]
    expected = [("start_forwarding", (requested, ())), ("open", None)]
    expected_peers = expected_original
    if effective_listener == _REBOUND_LISTEN:
        expected.append(("rebind", _REBOUND_LISTEN))
        expected_peers = expected_rebound
    ready_for_backend_read = expected[-1]
    peer_update = ("peers", expected_peers)
    assert handoff == [*expected, peer_update]

    backend_reads = [index for index, (event, _) in enumerate(probe.events) if event == "read_backend"]
    assert backend_reads, "the forwarding backend was never read"
    assert probe.events.index(ready_for_backend_read) < backend_reads[0] < probe.events.index(peer_update)
    assert original_peers == expected_original, "original poll mapping changed in place"
    assert rebound_peers == expected_rebound, "rebound poll mapping changed in place"


@pytest.mark.parametrize("connect", [(_PEER,), ()], ids=["with-connect", "without-connect"])
def test_derived_listener_fallback_preserves_connect_and_reports_missing_listen(probe, connect):
    probe.network_isolated = False
    probe.zenoh_connect = connect
    probe.derived_listen = _LISTEN
    probe.derived_error = "synthetic derived listener bind failure"
    probe.session.effective_config = TransportSettings(connect=connect)

    session, forwarding = DaemonApplication._startup_open_transport(probe)

    assert session is probe.session
    assert forwarding == ()
    assert probe.zenoh_listen == ()
    assert probe.zenoh_connect == connect
    assert probe._startup_network["listenDerived"] is False
    assert probe.session.config_reads > 0
    probe.assert_opened_once(listen=(_LISTEN,), connect=connect, derived=_LISTEN)
    diagnostics = probe.listen_diagnostics()
    expected = [_DERIVED_UNAVAILABLE, _LISTEN_ABSENT]
    if not connect:
        expected.append(_ENDPOINTS_UNSET)
    assert [event for _, _, event, _ in diagnostics] == expected
    level, component, _, fields = diagnostics[0]
    assert (level, component) == ("warn", "zenoh")
    assert fields["endpoint"] == _LISTEN
    assert fields["error"] == probe.derived_error
    assert fields["reason"] == "DERIVED_LISTEN_OPEN_FAILED"


def test_open_failure_propagates_without_finishing_transport_wiring(automatic_probe, monkeypatch):
    probe = automatic_probe
    error = RuntimeError("synthetic session open failure")
    probe.open_error = error

    def unexpected_rebind(_listener):
        pytest.fail("forwarding was rebound after the session failed to open")

    def unexpected_backend_read():
        pytest.fail("forwarding was polled after the session failed to open")

    monkeypatch.setattr(probe, "_rebind_forwarding_endpoint", unexpected_rebind)
    monkeypatch.setattr(probe, "_forwarding_backend", unexpected_backend_read)

    with pytest.raises(RuntimeError) as failure:
        DaemonApplication._startup_open_transport(probe)

    assert failure.value is error
    assert probe.phases.count(DaemonStartupPhase.ACTOR_RUNTIME_TRANSPORT) == 1
    probe.assert_opened_once(listen=(_LISTEN,), forwarding=(_LISTEN,))
    open_index = probe.events.index(("open", None))
    assert probe.events[open_index + 1:] == []
    assert not probe.listen_diagnostics()
