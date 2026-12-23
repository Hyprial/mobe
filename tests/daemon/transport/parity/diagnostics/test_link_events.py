"""Real link diagnostics of both transports (#2269).

Decision record (file header; no inline comments by repository rule):
- Every session is a real adapter behind the real
  ``TransportSessionAuthority``, opened as the daemon opens it. No test calls
  a diagnostics record function: the claim under test is that a real link
  closing, or a real peer mapping changing, produces the event and the count.
- The sink is given at construction, which is the only sink both adapters
  accept. The authority never replaces it, so these events are exactly what a
  daemon consumer of the native sink would see.
- Event names and field names are asserted as exact sets rather than compared
  between the two implementations in one run: an exact expectation is the same
  on both, so a difference fails on whichever transport has it. Expected names
  are the Python transport's, which is the reference.
- A peer closing its own session produces a real DELETE on the observer. A
  session's own close produces no link DELETE on either transport (measured
  on zenoh 1.9.0 and on the Python transport), so no such event is expected
  and none may be invented.
- The slow-sink test parks the drain thread inside the Python sink while the
  owner closes. Close must keep its deadline: queued events are delivered by
  the drain thread without any transport lock, never on the closing thread.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace

from mobe.core.edge.adapters.transport.transport.native.selection import (
    build_native_transport,
)
from mobe.core.edge.adapters.transport.transport.session_actor import (
    TransportSessionAuthority,
)

from ..conftest import AUTHORITY_OPTIONS, _default_config
from ..support import free_endpoint, wait_until

WAIT = 30.0
LINK_FIELDS = {
    "kind",
    "zid",
    "src",
    "dst",
    "peerNode",
    "localEphemeralPort",
    "peerMapPort",
}
DELETE_FIELDS = LINK_FIELDS | {
    "reason",
    "ageMs",
    "zenohLinkDeleteCount",
    "mapPeerRemapCount",
}


class Sink:
    """The native event sink: records (event name, fields) under a lock."""

    def __init__(self, park_on: str | None = None) -> None:
        self.rows: list[tuple[str, dict]] = []
        self._lock = threading.Lock()
        self._park_on = park_on
        self.entered = threading.Event()
        self.leave = threading.Event()

    def __call__(self, event: str, fields: dict) -> None:
        with self._lock:
            self.rows.append((event, dict(fields)))
        if event == self._park_on:
            self.entered.set()
            self.leave.wait(WAIT)

    def named(self, name: str) -> list[dict]:
        with self._lock:
            return [fields for event, fields in self.rows if event == name]


def open_with_sink(impl: str, sink: Sink, **config) -> TransportSessionAuthority:
    native = build_native_transport(
        replace(_default_config(), **config), implementation=impl, event_sink=sink
    )
    try:
        return TransportSessionAuthority(native, **AUTHORITY_OPTIONS)
    except BaseException:
        native.close()
        raise


def test_a_peer_close_counts_a_link_delete_and_reports_the_link(impl: str) -> None:
    endpoint = free_endpoint()
    owner_sink = Sink()
    owner = open_with_sink(impl, owner_sink, listen=(endpoint,))
    peer = open_with_sink(impl, Sink(), connect=(endpoint,))
    try:
        assert wait_until(lambda: owner_sink.named("zenoh.link.event")), (
            "no link event on either transport"
        )
        peer.close()
        deletes = []
        assert wait_until(
            lambda: any(
                fields["kind"] == "delete"
                for fields in owner_sink.named("zenoh.link.event")
            )
        ), f"no link delete on {impl}: {owner_sink.rows}"
        deletes = [
            fields
            for fields in owner_sink.named("zenoh.link.event")
            if fields["kind"] == "delete"
        ]
        assert len(deletes) == 1
        delete = deletes[0]
        assert set(delete) == DELETE_FIELDS
        assert delete["src"] == endpoint
        assert delete["zid"]
        assert delete["reason"] == "native-cause-unavailable"
        assert isinstance(delete["ageMs"], int) and delete["ageMs"] >= 0
        assert delete["zenohLinkDeleteCount"] == 1
        assert delete["mapPeerRemapCount"] == 0
        assert owner.link_diagnostic_counters() == {
            "map_peer_remap": 0,
            "zenoh_link_delete": 1,
        }

        puts = [
            fields
            for fields in owner_sink.named("zenoh.link.event")
            if fields["kind"] == "put"
        ]
        assert puts and all(set(fields) == LINK_FIELDS for fields in puts)
        transports = owner_sink.named("zenoh.transport.event")
        assert transports, f"no transport event on {impl}"
        assert all(set(fields) == {"kind", "zid", "whatami"} for fields in transports)
        assert {fields["kind"] for fields in transports} == {"put", "delete"}

        owner.close()
        closed = owner_sink.named("zenoh.session.closed")
        assert closed and closed[-1]["reason"] == "transport-close"
        assert set(closed[-1]) == {"zid", "reason"}
        assert len(deletes) == 1, "an own close must not invent a link delete"
    finally:
        owner.close()


def test_a_peer_changing_endpoints_counts_a_remap_and_survives_a_rebuild(
    impl: str,
) -> None:
    sink = Sink()
    session = open_with_sink(impl, sink, listen=())
    try:
        first = free_endpoint()
        second = free_endpoint()
        session.set_endpoint_peers({"node-a": first})
        session.set_endpoint_peers({"node-a": second})
        remaps = sink.named("zenoh.forwarding.map_peer_remap")
        assert len(remaps) == 1
        assert remaps[0] == {
            "peerNode": "node-a",
            "previousEndpoint": first,
            "currentEndpoint": second,
            "mapPeerRemapCount": 1,
        }

        session.set_endpoint_peers({})
        session.reconfigure_connect(())
        session.set_endpoint_peers({"node-a": second})
        assert len(sink.named("zenoh.forwarding.map_peer_remap")) == 1, (
            "an empty mapping and a rebuild must not forget the peer history"
        )
        assert session.link_diagnostic_counters() == {
            "map_peer_remap": 1,
            "zenoh_link_delete": 0,
        }
        session.set_endpoint_peers({"node-b": second})
        assert len(sink.named("zenoh.forwarding.map_peer_remap")) == 1, (
            "another peer at the same endpoint is not a remap of that peer"
        )
    finally:
        session.close()


def test_the_initial_opened_reaches_the_sink_exactly_once(impl: str) -> None:
    sink = Sink()
    session = open_with_sink(impl, sink, listen=())
    try:
        opened = sink.named("zenoh.session.opened")
        assert len(opened) == 1
        assert set(opened[0]) == {"zid", "listen", "connect", "reason"}
        assert opened[0]["reason"] == "initial"
        assert opened[0]["listen"] == [] and opened[0]["connect"] == []
        session.reconfigure_connect(())
        reasons = [fields["reason"] for fields in sink.named("zenoh.session.opened")]
        assert reasons == ["initial", "reconfigure"]
        rebuilt = sink.named("zenoh.session.rebuilt")
        assert len(rebuilt) == 1
        assert set(rebuilt[0]) == {"zid", "listen", "connect"}
        closed = sink.named("zenoh.session.closed")
        assert [fields["reason"] for fields in closed] == ["reconfigure"]
    finally:
        session.close()


def test_a_late_sink_still_receives_the_initial_opened_once() -> None:
    native = build_native_transport(
        replace(_default_config(), listen=()), implementation="rust", event_sink=None
    )
    sink = Sink()
    try:
        native._native.set_event_sink(sink)
        assert [fields["reason"] for fields in sink.named("zenoh.session.opened")] == [
            "initial"
        ]
        native.reconfigure_connect(())
        native._native.set_event_sink(sink)
        reasons = [fields["reason"] for fields in sink.named("zenoh.session.opened")]
        assert reasons == ["initial", "reconfigure"], (
            "the initial opened is delivered once, to the first real sink"
        )
    finally:
        native.close()


def test_close_keeps_its_deadline_while_the_sink_is_slow(impl: str) -> None:
    endpoint = free_endpoint()
    owner_sink = Sink(park_on="zenoh.link.event")
    owner = open_with_sink(impl, owner_sink, listen=(endpoint,))
    peer = open_with_sink(impl, Sink(), connect=(endpoint,))
    try:
        assert owner_sink.entered.wait(WAIT), "the sink was never entered"
        started = time.monotonic()
        owner.close()
        elapsed = time.monotonic() - started
        assert elapsed < 10.0, f"close waited {elapsed:.1f}s on a parked sink"
    finally:
        owner_sink.leave.set()
        peer.close()
        owner.close()
