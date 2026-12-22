"""Status IPC reads are inert projections, even when network owners stall.

S9 layer F (2026-12-09) deleted both cleanup paths the removed
``test_status_reads_do_not_cleanup_or_mutate_routes`` guarded
(``_clean_dead_interactive_sessions`` and ``_expire_stale_channel_routes``);
with no such method left, the guard could only pass vacuously.

Decision (2026-12-19, #1360, KP-198): the black-holed transport case proves
"status reads do not wait for the network" by order, not by wall time.  The
old case required the four status calls to finish within 0.5 seconds; CI
exceeded that twice (0.769 s on #284, 0.98 s on #1356) and the cause of
either run is unknown.  The case now starts the refresh
with ``hosts``, waits until the background ``session_health`` has been
entered on a refresh thread, and only then issues ``ping``, ``ps`` and
``targets`` while that probe is still held.  Each status call must return
before the probe is released.  The probe records how its wait ended because
the refresh lane swallows sample exceptions; after release the operation must
settle without an error.  The watchdog only keeps a broken case from
deadlocking: a probe that waits it out fails the case.
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.messaging.status.refresh import (
    CoalescedRefreshAuthority,
)
from tests.shell.diagnostics.test_ps_status_snapshot import (
    _TEST_APPLICATIONS,
    application,
)
from tests.support.network_owner_context import FunctionPoint, OwnerContextTracer


@pytest.fixture(autouse=True)
def _close_applications():  # type: ignore[no-untyped-def]
    yield
    while _TEST_APPLICATIONS:
        app = _TEST_APPLICATIONS.pop()
        app._status_refresh.close()
        if app._orgfs_runtime is not None:
            app._orgfs_runtime.close()
        app.agents.close()
        app._actor_hosts.shutdown(5.0)


class _HostPresence:
    def __init__(self, *nodes: str) -> None:
        self.nodes = nodes

    def raw_online_actors(self) -> tuple[str, ...]:
        return self.nodes

    def liveness_keeps(self, _actor: str) -> bool:
        return True


class _ChangingTransport:
    def __init__(self) -> None:
        self.status: dict[str, object] = {"state": "closed", "generation": 1}

    def session_health(self) -> dict[str, object]:
        return dict(self.status)

    def transport_info(self) -> dict[str, object]:
        return {}


_WATCHDOG_SECONDS = 30.0
_REFRESH_FIELDS = {"accepted", "queued", "operationId", "coalesced"}


class _BlackHoledTransport:
    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.entered_thread: int | None = None
        self.released_in_time: bool | None = None

    def session_health(self) -> dict[str, object]:
        self.entered_thread = threading.get_ident()
        self.entered.set()
        self.released_in_time = self.release.wait(_WATCHDOG_SECONDS)
        return {"state": "open"}

    def transport_info(self) -> dict[str, object]:
        return {}


def test_stalled_presence_evidence_ages_from_online_to_stale_then_unknown(
    tmp_path,
) -> None:
    now_ms = [10_000]
    app = application(tmp_path)
    app._status_refresh.close()
    app._status_refresh = CoalescedRefreshAuthority(
        actor_host=app._actor_hosts.host_for("status-refresh"),
        stale_after_ms=1_000,
        expire_after_ms=2_000,
        clock_ms=lambda: now_ms[0],
    )
    app._presence = _HostPresence("node-1", "remote-node")  # type: ignore[assignment]
    arrivals = [
        SimpleNamespace(
            identity=node,
            observed_at_ms=now_ms[0],
            kind="actor",
            change="put",
            admission="accepted",
        )
        for node in ("node-1", "remote-node")
    ]
    now_ms[0] = 10_500  # callback processing must not renew the sample time
    for event in arrivals:
        app._trace_presence_observation(event)

    fresh = app.handle("hosts", {})["hosts"]
    assert {row["status"] for row in fresh} == {"online"}
    assert {row["observedAtMs"] for row in fresh} == {10_000}
    assert {row["ageMs"] for row in fresh} == {500}
    assert {row["stale"] for row in fresh} == {False}

    now_ms[0] = 11_001
    stale = app.handle("hosts", {})["hosts"]
    assert {row["status"] for row in stale} == {"online"}
    assert {row["observedAtMs"] for row in stale} == {10_000}
    assert {row["ageMs"] for row in stale} == {1_001}
    assert {row["stale"] for row in stale} == {True}

    now_ms[0] = 12_001
    expired_but_present = app.handle("hosts", {})["hosts"]
    assert {row["status"] for row in expired_but_present} == {"online"}
    # The old arrival time remains truthful even though the materialized
    # liveliness set is current evidence that the hosts are still present.
    assert {row["observedAtMs"] for row in expired_but_present} == {10_000}
    assert {row["ageMs"] for row in expired_but_present} == {2_001}
    assert {row["stale"] for row in expired_but_present} == {True}

    app._presence.nodes = ("node-1",)
    app._trace_presence_observation(
        SimpleNamespace(
            identity="remote-node",
            observed_at_ms=12_002,
            kind="actor",
            change="delete",
            admission="accepted",
        )
    )
    removed = {row["nodeId"]: row for row in app.handle("hosts", {})["hosts"]}
    assert removed["remote-node"]["status"] == "unknown"
    assert removed["remote-node"]["observedAtMs"] == 12_002
    assert removed["remote-node"]["ageMs"] == 0
    assert removed["remote-node"]["stale"] is False


def test_refresh_settlement_publishes_new_endpoint_evidence(tmp_path) -> None:
    app = application(tmp_path)
    transport = _ChangingTransport()
    app._transport = transport  # type: ignore[assignment]
    transport.status = {"state": "open", "generation": 2}

    admission = app._request_status_refresh()
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        refresh_status = app._status_refresh_fields()
        if refresh_status["refreshState"] == "settled":
            break
        time.sleep(0.01)
    else:
        raise AssertionError("status refresh did not settle")

    ps = app.handle("ps", {})
    assert ps["zenoh"]["session"]["state"] == "open"
    assert ps["zenoh"]["session"]["generation"] == 2
    assert ps["zenoh"]["session"]["refreshOperationId"] == admission.operation_id
    assert ps["zenoh"]["session"]["refreshState"] == "settled"
    assert ps["tailnet"]["supported"] is False
    assert ps["tailnet"]["reason"] == "TAILNET_STATUS_PRODUCER_UNAVAILABLE"
    unsupported = app.handle("ps", {"refreshTailnetStatus": True})["refresh"]
    assert unsupported == {
        "accepted": False,
        "queued": False,
        "operationId": None,
        "coalesced": False,
        "reason": "TAILNET_STATUS_PRODUCER_UNAVAILABLE",
    }


def test_later_refresh_does_not_hide_earlier_operation_settlement(actor_host) -> None:
    now_ms = [10_000]
    generations = iter((1, 2, 3))
    authority = CoalescedRefreshAuthority(
        actor_host=actor_host,
        workers=1,
        settlement_limit=2,
        settlement_retention_ms=1_000,
        clock_ms=lambda: now_ms[0],
    )

    def settle_refresh() -> str:
        admission = authority.request(
            "endpoint", lambda: {"generation": next(generations)}
        )
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            status = authority.status("endpoint", operation_id=admission.operation_id)
            if status["refreshState"] == "settled":
                return admission.operation_id
            time.sleep(0.01)
        raise AssertionError("status refresh did not settle")

    try:
        first_operation_id = settle_refresh()
        now_ms[0] += 1
        second_operation_id = settle_refresh()

        assert second_operation_id != first_operation_id
        first = authority.status("endpoint", operation_id=first_operation_id)
        assert first["refreshOperationId"] == first_operation_id
        assert first["refreshState"] == "settled"

        now_ms[0] += 1
        settle_refresh()
        count_expired = authority.status(
            "endpoint", operation_id=first_operation_id
        )
        assert count_expired["refreshOperationId"] == first_operation_id
        assert count_expired["refreshState"] == "unknown-expired"

        now_ms[0] += 1_001
        age_expired = authority.status(
            "endpoint", operation_id=second_operation_id
        )
        assert age_expired["refreshOperationId"] == second_operation_id
        assert age_expired["refreshState"] == "unknown-expired"
    finally:
        assert authority.close()


def _settled(app: DaemonApplication, operation_id: str) -> dict[str, object]:
    deadline = time.monotonic() + _WATCHDOG_SECONDS
    while time.monotonic() < deadline:
        fields = app._status_refresh_fields(operation_id)
        if fields["refreshState"] != "queued":
            return fields
        time.sleep(0.01)
    raise AssertionError(f"status refresh {operation_id} did not settle")


def test_black_holed_transport_cannot_delay_or_enter_status_ipc_owner(
    tmp_path,
) -> None:
    app = application(tmp_path)
    transport = _BlackHoledTransport()
    app._transport = transport  # type: ignore[assignment]
    tracer = OwnerContextTracer(
        owners=(FunctionPoint.from_callable("status_ipc", DaemonApplication.handle),),
        boundaries=(
            FunctionPoint.from_callable(
                "transport_health", _BlackHoledTransport.session_health
            ),
        ),
    )

    try:
        with tracer.installed():
            hosts = app.handle("hosts", {"refresh": True})
            assert transport.released_in_time is None
            assert transport.entered.wait(_WATCHDOG_SECONDS)
            assert transport.entered_thread != threading.get_ident()
            ping = app.handle("ping", {})
            ps = app.handle("ps", {"refresh": True})
            targets = app.handle("targets", {})
            assert transport.released_in_time is None
    finally:
        transport.release.set()

    host_refresh = hosts["refresh"]
    ps_refresh = ps["refresh"]
    settlement = _settled(app, host_refresh["operationId"])
    assert transport.released_in_time is True
    assert settlement["refreshState"] == "settled"
    assert settlement["lastError"] is None
    assert ping["running"] is True
    assert isinstance(host_refresh["operationId"], str)
    assert host_refresh["accepted"] is True
    assert host_refresh["queued"] is True
    assert isinstance(ps_refresh["operationId"], str)
    assert ps_refresh["operationId"] == host_refresh["operationId"]
    assert host_refresh["coalesced"] is False
    assert ps_refresh["coalesced"] is True
    assert ps_refresh["accepted"] is True
    assert ps_refresh["queued"] is True
    assert not _REFRESH_FIELDS.intersection(hosts)
    assert not _REFRESH_FIELDS.intersection(ps)
    assert "targets" in targets
