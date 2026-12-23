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
  owner closes. Close stops admission and drains everything accepted before
  its end marker on the drain thread, holding no transport lock. While the
  sink is parked the close attempt keeps its deadline and times out; once the
  sink is released a retry finishes the drain and every event is delivered.
- The sink is supplied before the first session opens, so nothing is replayed
  to a later sink: a later sink sees later events only, and the binding's
  construction-time logging covers the events that preceded it.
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
        assert wait_until(
            lambda: {fields["kind"] for fields in owner_sink.named("zenoh.transport.event")}
            == {"put", "delete"}
        ), f"the transport DELETE did not follow the link DELETE on {impl}"
        transports = owner_sink.named("zenoh.transport.event")
        assert all(set(fields) == {"kind", "zid", "whatami"} for fields in transports)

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
        assert wait_until(
            lambda: len(sink.named("zenoh.forwarding.map_peer_remap")) == 1
        ), f"no remap event on {impl}: {sink.rows}"
        remaps = sink.named("zenoh.forwarding.map_peer_remap")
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
        session.set_endpoint_peers({"node-a": free_endpoint()})
        assert wait_until(
            lambda: len(sink.named("zenoh.forwarding.map_peer_remap")) == 2
        ), "the drain must not lag a second remap"

    finally:
        session.close()


def test_the_initial_opened_reaches_the_sink_exactly_once(impl: str) -> None:
    sink = Sink()
    session = open_with_sink(impl, sink, listen=())
    try:
        assert wait_until(lambda: sink.named("zenoh.session.opened")), (
            f"no initial opened on {impl}"
        )
        opened = sink.named("zenoh.session.opened")
        assert len(opened) == 1
        assert set(opened[0]) == {"zid", "listen", "connect", "reason"}
        assert opened[0]["reason"] == "initial"
        assert opened[0]["listen"] == [] and opened[0]["connect"] == []
        session.reconfigure_connect(())
        assert wait_until(
            lambda: [fields["reason"] for fields in sink.named("zenoh.session.opened")]
            == ["initial", "reconfigure"]
        ), f"the reconfigure sequence is incomplete on {impl}: {sink.rows}"
        assert wait_until(lambda: sink.named("zenoh.session.closed"))
        rebuilt = sink.named("zenoh.session.rebuilt")
        assert len(rebuilt) == 1
        assert set(rebuilt[0]) == {"zid", "listen", "connect"}
        closed = sink.named("zenoh.session.closed")
        assert [fields["reason"] for fields in closed] == ["reconfigure"]
    finally:
        session.close()


def test_a_late_sink_sees_later_events_only_without_a_stale_replay() -> None:
    native = build_native_transport(
        replace(_default_config(), listen=()), implementation="rust", event_sink=None
    )
    sink = Sink()
    try:
        native._native.set_event_sink(sink)
        assert sink.named("zenoh.session.opened") == [], (
            "nothing is replayed: the construction-time sink logged the initial opened"
        )
        native.reconfigure_connect(())
        assert wait_until(
            lambda: [fields["reason"] for fields in sink.named("zenoh.session.opened")]
            == ["reconfigure"]
        ), f"a later sink sees later events: {sink.rows}"
        native._native.set_event_sink(sink)
        native.reconfigure_connect(())
        assert wait_until(
            lambda: [fields["reason"] for fields in sink.named("zenoh.session.opened")]
            == ["reconfigure", "reconfigure"]
        ), f"a replaced sink gets no second copy of an event: {sink.rows}"
        assert all(
            fields["reason"] != "initial" for fields in sink.named("zenoh.session.opened")
        ), "a rebuilt session must not replay a stale initial opened"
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
        timed_out = False
        try:
            owner.close()
        except (TimeoutError, RuntimeError):
            timed_out = True
        elapsed = time.monotonic() - started
        assert elapsed < 20.0, f"close waited {elapsed:.1f}s past its deadline"
        accepted = len(owner_sink.rows)
        owner_sink.leave.set()

        def retry_close() -> bool:
            deadline = time.monotonic() + WAIT
            while True:
                try:
                    owner.close()
                    return True
                except (TimeoutError, RuntimeError):
                    if time.monotonic() >= deadline:
                        return False
                    time.sleep(0.05)

        assert retry_close(), "the close retry never finished the drain"
        assert wait_until(
            lambda: bool(owner_sink.named("zenoh.session.closed"))
        ), f"the drain did not finish on {impl}: {owner_sink.rows}"
        closed = owner_sink.named("zenoh.session.closed")
        assert closed[-1]["reason"] == "transport-close"
        if impl == "rust":
            assert timed_out, "a parked sink makes the Rust close time out, not hang"
            assert len(owner_sink.rows) >= accepted + 1, (
                "an event accepted before the end marker was discarded"
            )
    finally:
        owner_sink.leave.set()
        peer.close()
        owner.close()


def test_a_mapped_link_reports_its_peer_and_both_ports(impl: str) -> None:
    endpoint = free_endpoint()
    owner_sink = Sink()
    owner = open_with_sink(impl, owner_sink, listen=(endpoint,))
    peer = None
    try:
        owner.set_endpoint_peers({"node-a": endpoint})
        peer = open_with_sink(impl, Sink(), connect=(endpoint,))
        assert wait_until(
            lambda: any(
                fields["kind"] == "put" and fields["peerNode"] == "node-a"
                for fields in owner_sink.named("zenoh.link.event")
            )
        ), f"no mapped link PUT on {impl}: {owner_sink.rows}"
        peer.close()
        assert wait_until(
            lambda: any(
                fields["kind"] == "delete" and fields["peerNode"] == "node-a"
                for fields in owner_sink.named("zenoh.link.event")
            )
        ), f"no mapped link DELETE on {impl}: {owner_sink.rows}"
        delete = next(
            fields
            for fields in owner_sink.named("zenoh.link.event")
            if fields["kind"] == "delete" and fields["peerNode"] == "node-a"
        )
        mapped_endpoint = delete["src"] if delete["src"] == endpoint else delete["dst"]
        other = delete["dst"] if mapped_endpoint == delete["src"] else delete["src"]
        assert delete["peerMapPort"] == int(mapped_endpoint.rsplit(":", 1)[1])
        assert delete["localEphemeralPort"] == int(other.rsplit(":", 1)[1])
    finally:
        if peer is not None:
            peer.close()
        owner.close()
