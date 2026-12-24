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
- The slow-sink tests park the drain thread inside the Python sink while the
  owner closes, once on an early link event and once on the final ``closed``.
  Close follows Python's ``join_stopped``: it stops admission, waits at most
  one second for the backlog, logs ``zenoh.thread.still_running`` and returns
  success within its own deadline. The parked events are delivered after the
  sink is released, in acceptance order, with exactly one ``closed``.
- The sink is supplied before the first session opens, so nothing is replayed
  to a later sink: a later sink sees later events only, and the binding's
  construction-time logging covers the events that preceded it.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import replace
from queue import SimpleQueue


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
        assert delete["peerNode"] is None
        assert delete["localEphemeralPort"] is None
        assert delete["peerMapPort"] is None, (
            "an unmapped link attributes no peer and no ports"
        )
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
        deletes = [
            fields
            for fields in owner_sink.named("zenoh.link.event")
            if fields["kind"] == "delete"
        ]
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


def test_reconfigure_logs_without_a_callable(impl: str, caplog) -> None:
    with caplog.at_level("INFO"):
        native = build_native_transport(
            replace(_default_config(), listen=()), implementation=impl, event_sink=None
        )
        try:
            native.reconfigure_connect(())
            messages = [
                "zenoh.session.opened zid=",
                "zenoh.session.closed zid=",
                "zenoh.session.rebuilt zid=",
            ]
            assert wait_until(
                lambda: all(
                    any(
                        record.getMessage().startswith(prefix)
                        and record.__dict__.get("event") == prefix.split(" zid=")[0]
                        for record in caplog.records
                    )
                    for prefix in messages
                )
            ), f"missing diagnostic logs on {impl}: {[r.getMessage() for r in caplog.records]}"
            rebuilt = next(
                record
                for record in caplog.records
                if record.getMessage().startswith("zenoh.session.rebuilt ")
            )
            assert rebuilt.__dict__["zid"]
            assert rebuilt.__dict__["listen"] == []
        finally:
            native.close()


def test_close_logs_still_running_once_while_the_sink_is_slow(impl: str, caplog) -> None:
    endpoint = free_endpoint()
    owner_sink = Sink(park_on="zenoh.link.event")
    owner = open_with_sink(impl, owner_sink, listen=(endpoint,))
    peer = open_with_sink(impl, Sink(), connect=(endpoint,))
    try:
        assert owner_sink.entered.wait(WAIT), "the sink was never entered"
        started = time.monotonic()
        owner.close()
        elapsed = time.monotonic() - started
        assert elapsed < 10.0, f"close waited {elapsed:.1f}s past its budget"
        accepted = len(owner_sink.rows)
        accepted_rows = list(owner_sink.rows)
        owner_sink.leave.set()
        assert wait_until(
            lambda: any(
                record.getMessage().startswith("zenoh.thread.still_running")
                for record in caplog.records
            )
        ), f"the busy event thread was not reported on {impl}"
        assert wait_until(
            lambda: bool(owner_sink.named("zenoh.session.closed"))
        ), f"the parked backlog was never delivered on {impl}: {owner_sink.rows}"
        closed = owner_sink.named("zenoh.session.closed")
        assert len(closed) == 1, f"closed must arrive exactly once: {closed}"
        assert closed[0]["reason"] == "transport-close"
        assert owner_sink.rows[:accepted] == accepted_rows, (
            f"an accepted event was discarded or reordered on {impl}"
        )
        assert owner_sink.rows[-1][0] == "zenoh.session.closed", (
            f"delivery kept acceptance order on {impl}: {owner_sink.rows}"
        )
        if impl == "rust":
            owner.close()
            warnings = [
                record
                for record in caplog.records
                if record.getMessage().startswith("zenoh.thread.still_running")
            ]
            assert len(warnings) == 1, "a repeated close must not warn again"
    finally:
        owner_sink.leave.set()
        peer.close()
        owner.close()


def test_close_returns_while_the_final_closed_event_is_parked(impl: str) -> None:
    sink = Sink(park_on="zenoh.session.closed")
    session = open_with_sink(impl, sink, listen=())
    try:
        if impl == "python":
            closer = threading.Thread(target=session.close)
            closer.start()
            assert sink.entered.wait(WAIT), (
                "Python emits closed on its closing thread, so the callback "
                "must be entered there; only Rust returns while it is parked"
            )
            sink.leave.set()
            closer.join(WAIT)
            assert not closer.is_alive(), "Python's close did not finish"
        else:
            started = time.monotonic()
            session.close()
            elapsed = time.monotonic() - started
            assert elapsed < 10.0, f"close waited {elapsed:.1f}s on the final callback"
            sink.leave.set()
        assert wait_until(lambda: len(sink.named("zenoh.session.closed")) == 1)
        assert sink.named("zenoh.session.closed")[0]["reason"] == "transport-close"
    finally:
        sink.leave.set()
        session.close()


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


def test_a_sink_may_close_the_session_through_the_authority(caplog) -> None:
    """The indirect close of queue rule 7, on the real authority (rust only).

    The sink runs on the event thread, not on an authority lane, so its close
    is executed by the authority's control lane while the event thread waits
    for it: the cycle a thread-id check alone cannot see. Close must finish
    within its own five-second budget. The control lane is not the event
    thread, so its drain wait applies: it waits at most one second, reports
    the busy worker with exactly one ``zenoh.thread.still_running`` warning
    and succeeds. The trigger is ``rebuilt``: the Python transport delivers
    the initial ``opened`` synchronously while the session is still being
    constructed. Measured on Python, which stays unchanged: the same close
    raises the authority's ``TimeoutError`` (``transport operation ...
    remains accepted``), so this behavior is a Rust contract, not a parity
    one.
    """

    outcome = SimpleQueue()
    holder = {}

    def sink(event: str, fields: dict) -> None:
        if event != "zenoh.session.rebuilt":
            return
        started = time.monotonic()
        try:
            holder["session"].close()
        except Exception as error:
            outcome.put((error, time.monotonic() - started))
        else:
            outcome.put((None, time.monotonic() - started))

    session = open_with_sink("rust", sink)
    holder["session"] = session
    try:
        session.reconfigure_connect((free_endpoint(),))
        error, elapsed = outcome.get(timeout=WAIT)
        assert error is None, f"close from the sink failed: {error}"
        assert elapsed < 5.0, f"close exceeded its own budget: {elapsed:.1f}s"
        assert session.session_health()["closed"]
        warnings = [
            record
            for record in caplog.records
            if record.getMessage().startswith("zenoh.thread.still_running")
        ]
        assert len(warnings) == 1, (
            "the worker parked in this sink is reported once: "
            f"{[r.getMessage() for r in caplog.records]}"
        )
    finally:
        session.close()


def test_close_skips_the_warning_while_the_worker_is_inside_the_logger(caplog) -> None:
    """Rule 8's logger branch: a worker blocked in the logger is not reported.

    The warning itself would hang on that same logger, so close succeeds in
    silence instead. Rust only: the Python transport has no sink phases.
    """

    class ParkingHandler(logging.Handler):
        def __init__(self) -> None:
            super().__init__()
            self.entered = threading.Event()
            self.leave = threading.Event()

        def emit(self, record: logging.LogRecord) -> None:
            self.entered.set()
            self.leave.wait(WAIT)

    logger = logging.getLogger(
        "mobe.core.edge.adapters.transport.transport.zenoh.transport"
    )
    handler = ParkingHandler()
    logger.addHandler(handler)
    caplog.set_level("INFO")
    native = build_native_transport(
        replace(_default_config(), listen=()), implementation="rust", event_sink=None
    )
    try:
        assert handler.entered.wait(WAIT), "the event worker never reached the logger"
        started = time.monotonic()
        native.close()
        assert time.monotonic() - started < 10.0, "close hung on the parked logger"
        assert not any(
            record.getMessage().startswith("zenoh.thread.still_running")
            for record in caplog.records
        ), "a worker inside the logger must not be warned about"
    finally:
        handler.leave.set()
        logger.removeHandler(handler)
        native.close()
