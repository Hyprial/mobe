"""Per-IPC-method / per-session-command cost counters (``ps`` → ``daemon.ipcStats``).

The counters exist to attribute the daemon's unexplained idle CPU, so what
they must never do is lie in a way two snapshots cannot detect: miss a call,
lose an error, grow without bound under hostile method names, or count the
same CPU on both sides of the IPC/actor boundary.  Each test below pins one
of those properties through the real dispatch (``_response`` with a JSON
line), because in-process ``handle`` calls deliberately bypass the counters.

Decision 2026-11-01 (0.5.5.3 shards-green): the cells runState payload is a
per-request observation cut — observedAtMs and the RunProjection publish
revision advance on every ps call by contract — so the skipped-rebuild
equality drops exactly those two fields and still compares every other
runState field between the skipped and the fresh cut.

Decision 2026-11-22: three test-harness effects made
``test_four_sides_cover_a_pure_heartbeat_load`` flaky after PR #3070 removed
redundant ``chmod`` / ``st_uid`` work and shrank steady heartbeats (~0.5 ms
each): (1) the single uncharged ``after = _stats(app)`` (``app.handle("ps",
{})``) snapshot took a visible slice of a 40-beat ``processCpuSeconds`` delta;
(2) calling ``_heartbeat(app)`` inside the timed window charged client-side
``json.dumps(...).encode()`` to the same process's ``processCpuSeconds``
denominator — work that in production runs in a separate client process; and
(3) under ``pytest``, imported modules (such as ``lark_oapi``) leave hundreds
of thousands of GC-tracked objects in memory, so an automatic cyclic GC sweep
triggered mid-loop adds ~10-147 ms of uncharged ``process_time()``.
Pre-encoding client wire bytes ``raw`` and warming ``app._response(raw)``
outside the window (still exercising server-side ``json.loads`` and
``_timed_handle`` on every measured beat), running ``gc.collect()``, and
pausing automatic cyclic GC (``gc.disable()`` / ``finally: gc.enable()``, while
reference counting still reclaims acyclic objects immediately) over a
``range(500)`` window keeps the ``>= 0.70`` contract threshold unchanged and
deterministic.

Decision 2026-11-27: the pure heartbeat window uses the application-owned
``_ipc_stats_snapshot()`` so the measurement denominator contains no unbilled
``ps`` request, and its coverage numerator is ``coverageCpuMs`` as defined by
``src/mobe/core/edge/api/ipc/ipc_stats.py:83,91``.

Decision S9-A (the legacy session register/heartbeat/refresh methods are
deleted): the steady load is a fenced member call (``identity.whoami`` with
the member's session ref), so
the pure-heartbeat coverage window became the pure member-call window (same
GC/pre-encoding discipline, same ``>= 0.70``) and the error-count tests use a
call the session fence refuses (``message.pending.list`` with a ref no
member holds).  The ``sessionActor``, ``sessionPersistenceIo`` and
``agentActor */session`` rows can no longer be driven by a live method: their
only remaining sender unregisters an interactive-session row that only the
deleted methods wrote.  The tests that drove them through register/heartbeat/
refresh, and the heartbeat bind-skip and liveness tests, went with the methods;
``ps`` still pins those keys and the totals still sum them.  The skipped-rebuild
equality is driven by exact liveness rebinds of a live member.
"""

from __future__ import annotations

import gc
import inspect
import json
import time
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.edge.api.ipc.ipc_stats import OTHER_KEY, CallCostCounters
from mobe.core.edge.api.ipc.router import _IPC_STATS_METHODS
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY


from mobe.core.app.daemon_wiring import daemon_dependencies as _app_injections
from tests.support.members import bring_member_online

class _NoHarness:
    def status(self) -> tuple[()]:
        return ()


class _Presence:
    def actor_online(self, actor: str) -> bool:
        return False

    def online_actors(self) -> tuple[str, ...]:
        return ()

    def online_mailboxes(self) -> tuple[str, ...]:
        return ()


class _Inbox:
    """Just enough inbox for ``ps``: nothing pending, nothing held."""

    def pending_all(self) -> tuple[()]:
        return ()

    def outbox_count(self) -> int:
        return 0

    def custody_count(self) -> int:
        return 0


def _application(tmp_path: Path) -> DaemonApplication:
    application = DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id="node-1",
        owner="op",
        **_app_injections(),
    )
    application._harnesses = _NoHarness()  # type: ignore[assignment]
    application._presence = _Presence()  # type: ignore[assignment]
    application._inbox = _Inbox()  # type: ignore[assignment]
    return application


def _close_application(application: DaemonApplication) -> None:
    application._close()
    application._close_home_lease()


@pytest.fixture
def app(tmp_path: Path):  # type: ignore[no-untyped-def]
    application = _application(tmp_path)
    yield application
    _close_application(application)


def _ipc(app: DaemonApplication, method: str, params: dict[str, Any]) -> dict:
    return app._response(
        json.dumps(
            {"version": 1, "id": f"req-{method}", "method": method, "params": params}
        ).encode()
    )


def _stats(app: DaemonApplication) -> dict[str, Any]:
    return app.handle("ps", {})["daemon"]["ipcStats"]


def _stats_once_agent_recorded(
    app: DaemonApplication, key: str, *, calls: int = 1, timeout: float = 2.0
) -> dict[str, Any]:
    """Stats after the agent actor has recorded ``key`` at least ``calls`` times.

    The agent actor records a command's cost in a ``finally`` after
    ``_dispatch`` -- and ``_dispatch`` is what publishes the completion the
    IPC call waits on.  So an IPC call can return before its agentActor row
    exists; reading stats straight away races the actor thread (CI unit
    33401: ``agentActor == {}``).  Wait, bounded, for the row itself.
    """

    deadline = time.monotonic() + timeout
    block = _stats(app)
    while block["agentActor"].get(key, {}).get("calls", 0) < calls:
        if time.monotonic() >= deadline:
            break
        time.sleep(0.01)
        block = _stats(app)
    return block


def _member_online(app: DaemonApplication) -> None:
    bring_member_online(app, "alice", "session-1", cwd="/work/alice")


def _member_call(app: DaemonApplication) -> dict:
    """One fenced IPC call as the member: the steady load after S9."""

    return _ipc(app, "identity.whoami", {"actor": "alice", "sessionRef": "session-1"})


# -- the aggregate itself ----------------------------------------------------


def test_buckets_partition_calls_and_errors_are_counted() -> None:
    counters = CallCostCounters({"m"}, wall=True)
    for wall in (0.0005, 0.005, 0.05, 0.5, 0.0009):
        counters.record("m", cpu_seconds=0.001, wall_seconds=wall)
    counters.record("m", cpu_seconds=0.0, wall_seconds=0.0001, error=True)

    row = counters.snapshot()["m"]
    assert row["calls"] == 6
    assert row["errors"] == 1
    assert (row["lt1ms"], row["lt10ms"], row["lt100ms"], row["ge100ms"]) == (
        3,
        1,
        1,
        1,
    )
    assert row["lt1ms"] + row["lt10ms"] + row["lt100ms"] + row["ge100ms"] == 6
    assert row["threadCpuMs"] == pytest.approx(5.0)
    assert row["maxWallMs"] == pytest.approx(500.0)


def test_unknown_names_fold_into_one_bounded_key() -> None:
    counters = CallCostCounters({"known"}, wall=False)
    for index in range(500):
        counters.record(f"invented-{index}", cpu_seconds=0.0)
    counters.record("known", cpu_seconds=0.0)

    snapshot = counters.snapshot()
    assert set(snapshot) == {OTHER_KEY, "known"}
    assert snapshot[OTHER_KEY]["calls"] == 500
    # The actor shape carries no wall fields: queue wait is not its cost.
    assert set(snapshot["known"]) == {"calls", "errors", "threadCpuMs"}


def test_method_keys_are_registered_and_cover_retired_inline_controls() -> None:
    """The bounded counter allowlist survives the move to registry dispatch."""

    assert _IPC_STATS_METHODS <= set(METHOD_REGISTRY.names)
    assert {"down", "ping", "ps", "shutdown", "worker.channel.request"} <= _IPC_STATS_METHODS


# -- through the real IPC dispatch ------------------------------------------


def test_one_call_counts_once_with_non_negative_cpu(app: DaemonApplication) -> None:
    before = _stats(app)["methods"].get("ping", {"calls": 0})["calls"]
    reply = _ipc(app, "ping", {})
    assert "error" not in reply

    row = _stats(app)["methods"]["ping"]
    assert row["calls"] == before + 1
    assert row["errors"] == 0
    assert row["threadCpuMs"] >= 0
    assert row["wallMs"] >= 0
    assert row["lt1ms"] + row["lt10ms"] + row["lt100ms"] + row["ge100ms"] == row["calls"]


def test_worker_envelope_refusal_is_charged_to_relay_key(app: DaemonApplication) -> None:
    method = "worker.channel.request"
    reply = _ipc(app, method, {})
    assert reply["error"]["code"] == "INVALID_ARGUMENT"

    methods = _stats(app)["methods"]
    assert methods[method]["calls"] == 1
    assert methods[method]["errors"] == 1
    assert OTHER_KEY not in methods


def test_error_reply_increments_errors(app: DaemonApplication) -> None:
    reply = _ipc(app, "message.pending.list", {"from": "nobody", "sessionRef": "no-session"})
    assert "error" in reply

    row = _stats(app)["methods"]["message.pending.list"]
    assert row["calls"] == 1
    assert row["errors"] == 1


def test_unknown_method_folds_into_other(app: DaemonApplication) -> None:
    for name in ("no.such.method", "another.invented.name"):
        reply = _ipc(app, name, {})
        assert reply["error"]["code"] == "METHOD_NOT_FOUND"

    methods = _stats(app)["methods"]
    assert "no.such.method" not in methods
    assert "another.invented.name" not in methods
    assert methods[OTHER_KEY]["calls"] == 2
    assert methods[OTHER_KEY]["errors"] == 2


def test_in_process_handle_is_not_charged(app: DaemonApplication) -> None:
    """Only socket requests are "IPC"; restore/lifecycle self-calls are not."""

    app.handle("ping", {})
    assert "ping" not in _stats(app)["methods"]


def test_ps_exposes_the_block_with_process_cpu(app: DaemonApplication) -> None:
    daemon = app.handle("ps", {})["daemon"]
    block = daemon["ipcStats"]
    assert daemon["ipcClients"] == {
        "active": 0,
        "highWater": 0,
        "limit": 64,
        "saturated": False,
    }
    assert set(block) == {
        "sinceMs",
        "processCpuSeconds",
        "coverageCpuMs",
        "methods",
        "sessionActor",
        "agentActor",
        "effectAdmission",
        "sessionPersistenceIo",
        "statePersistence",
        "runtime",
        "runtimeOverflowFolds",
        "instrumentedCpuMs",
        "ipcPathCpuMs",
    }
    assert isinstance(block["processCpuSeconds"], float)
    assert block["processCpuSeconds"] > 0
    assert isinstance(block["sinceMs"], int)
    # Additive: the pre-existing daemon keys are untouched.
    for key in ("running", "pid", "epoch", "nodeId", "owner", "socket"):
        assert key in daemon


def test_ipc_client_high_water_survives_after_clients_leave(
    app: DaemonApplication,
) -> None:
    clients = {object(), object(), object()}
    with app._ipc_clients_lock:
        app._ipc_clients.update(clients)  # type: ignore[arg-type]
    assert app._ipc_client_status()["highWater"] == 3
    with app._ipc_clients_lock:
        app._ipc_clients.difference_update(clients)  # type: ignore[arg-type]
    assert app._ipc_client_status() == {
        "active": 0,
        "highWater": 3,
        "limit": 64,
        "saturated": False,
    }


def test_instrumented_cpu_never_exceeds_process_cpu(app: DaemonApplication) -> None:
    """The calibration contract's upper bound, in-process.

    CPU summed over all six sides over a window must not exceed the process
    CPU delta of the same window.  If any side read a clock that includes
    another thread (process CPU instead of thread CPU), work would be
    counted twice and this breaks.

    A concurrent, uninstrumented CPU burner makes the bound sharp: it is one
    more disjoint thread, so instrumented + burner must still fit in Δ.  A
    side that read process CPU would also absorb the burner's CPU during its
    own spans, which is exactly the double counting the bound exists to
    catch -- without the burner that excess can hide in the uncovered slack.
    """

    import threading
    import time

    _member_online(app)
    _member_call(app)
    stop = threading.Event()
    burned: list[float] = []

    def burn() -> None:
        started = time.thread_time()
        while not stop.is_set():
            sum(range(500))
            # Yield the GIL each slice so the heartbeats still make progress;
            # the burner only needs to be running DURING the timed spans.
            time.sleep(0)
        burned.append(time.thread_time() - started)

    before = _stats(app)
    burner = threading.Thread(target=burn)
    burner.start()
    try:
        for index in range(20):
            assert "error" not in _member_call(app)
            # Agent-actor-heavy work too (registry insert + projection
            # rebuild on that thread), so every side has spans long enough
            # to absorb the burner if it read the wrong clock.
            created = _ipc(app, "agent.create", {"name": f"bound-{index}"})
            assert "error" not in created, created
    finally:
        stop.set()
        burner.join()
    after = _stats(app)

    instrumented_ms = after["instrumentedCpuMs"] - before["instrumentedCpuMs"]
    ipc_path_ms = after["ipcPathCpuMs"] - before["ipcPathCpuMs"]
    burner_ms = 1000 * burned[0]
    delta_ms = 1000 * (after["processCpuSeconds"] - before["processCpuSeconds"])
    # Totals are rounded to 0.001 ms per row per snapshot; allow that much.
    assert 0 < ipc_path_ms <= instrumented_ms + 0.01
    assert instrumented_ms + burner_ms <= delta_ms + 0.5, (
        instrumented_ms,
        burner_ms,
        delta_ms,
    )


def test_four_sides_cover_a_pure_member_call_load(app: DaemonApplication) -> None:
    """Coverage of a member-call-only window clears the contract's 70 %."""

    _member_online(app)
    raw = json.dumps(
        {
            "version": 1,
            "id": "req-identity.whoami",
            "method": "identity.whoami",
            "params": {"actor": "alice", "sessionRef": "session-1"},
        }
    ).encode()
    for _ in range(5):
        assert "error" not in app._response(raw)
    gc.collect()
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        before = app._ipc_stats_snapshot()
        for _ in range(500):
            assert "error" not in app._response(raw)
        after = app._ipc_stats_snapshot()
    finally:
        if was_enabled:
            gc.enable()
    coverage_ms = after["coverageCpuMs"] - before["coverageCpuMs"]
    delta_ms = 1000 * (after["processCpuSeconds"] - before["processCpuSeconds"])
    assert coverage_ms / delta_ms >= 0.70, (coverage_ms, delta_ms)


def test_background_state_work_is_not_folded_into_ipc_path(
    app: DaemonApplication,
) -> None:
    """S9 layer F3 (2026-12-09) deleted the session effect command used here.

    ``SetMailboxRole`` with the current value is the background write now.
    """
    enabled = app.desired_state.load().as_mailbox
    before = _stats(app)
    app._state_persistence.settled_desired.set_mailbox_role(enabled)
    after = _stats(app)

    row = after["statePersistence"]["SetMailboxRole/background"]
    assert row["calls"] == 1
    state_delta = row["threadCpuMs"]
    assert after["instrumentedCpuMs"] - before["instrumentedCpuMs"] == pytest.approx(
        state_delta, abs=0.01
    )
    assert after["ipcPathCpuMs"] - before["ipcPathCpuMs"] == pytest.approx(
        0.0, abs=0.01
    )


def test_totals_are_the_sums_of_their_sides(app: DaemonApplication) -> None:
    _member_online(app)
    _member_call(app)
    _ipc(app, "agent.create", {"name": "bob"})
    block = _stats_once_agent_recorded(app, "CreateAgentCommand/other")

    def side(name: str, suffix: str = "") -> float:
        return sum(
            row["threadCpuMs"]
            for key, row in block[name].items()
            if key.endswith(suffix)
        )

    common = side("methods") + side("sessionActor") + side("effectAdmission")
    assert block["instrumentedCpuMs"] == pytest.approx(
        common
        + side("agentActor")
        + side("sessionPersistenceIo")
        + side("statePersistence"),
        abs=0.01,
    )
    assert block["ipcPathCpuMs"] == pytest.approx(
        common
        + side("agentActor", "/session")
        + side("sessionPersistenceIo", "/ipc")
        + side("statePersistence", "/ipc"),
        abs=0.01,
    )


def test_counters_off_switch_skips_recording(app: DaemonApplication) -> None:
    app._ipc_stats.enabled = False
    _ipc(app, "ping", {})
    app._ipc_stats.enabled = True
    assert "ping" not in _stats(app)["methods"]


# -- option (a): the exact-binding bind skips the projection rebuild --------


def _agent_actor_module():  # type: ignore[no-untyped-def]
    from mobe.core.domain.cells.kinds.agent.actor import _AgentGeneration

    # The inherited bind method uses the generation-operations module's
    # imported global, not the package face or the function-definition module.
    return inspect.getmodule(_AgentGeneration._bind)


def test_skipped_rebuild_leaves_ps_and_targets_identical_to_a_fresh_one(
    app: DaemonApplication,
) -> None:
    now = [1000.0]
    app._clock = lambda: now[0]  # type: ignore[method-assign]
    bring_member_online(app, "alice", "session-1", cwd="/work/alice", live=True)
    uri = app.agents.get("alice").uri  # type: ignore[union-attr]

    def rebind(session_id: str = "session-1") -> None:
        app._agent_liveness.bind(
            uri, harness="claude", runtime="interactive", session_id=session_id
        )

    for _ in range(3):
        now[0] += 1.0
        rebind()
    rebind("elsewhere")
    for _ in range(3):
        now[0] += 1.0
        rebind()

    observations: list[tuple[int, int]] = []

    def observed() -> tuple[object, object]:
        agents = app.handle("ps", {})["agents"]
        for row in agents:
            # GUI run-state adds per-read observation coordinates. Compare all
            # state/coverage fields, but not a fresh sample's time/revision.
            state = row["runState"]
            observations.append((state.pop("observedAtMs"), state.pop("revision")))
        return agents, app.handle("targets", {})

    skipped = observed()
    actor = app._agent_session_domains.agent
    _agent_actor_module()._refresh_projection(
        actor._projection, actor._registry, actor._liveness, actor.version
    )
    assert observed() == skipped
    assert len(observations) == 2
    assert observations[1][0] >= observations[0][0]
    assert observations[1][1] > observations[0][1]


# -- the /session origin discriminator, both directions ----------------------


def _row_sum(block: dict[str, Any], side: str, suffix: str = "") -> float:
    return sum(
        row["threadCpuMs"]
        for key, row in block[side].items()
        if key.endswith(suffix)
    )


def _non_agent_ms(block: dict[str, Any]) -> float:
    return (
        _row_sum(block, "methods")
        + _row_sum(block, "sessionActor")
        + _row_sum(block, "effectAdmission")
        + _row_sum(block, "sessionPersistenceIo")
        + _row_sum(block, "statePersistence")
    )


def _non_agent_ipc_ms(block: dict[str, Any]) -> float:
    return (
        _row_sum(block, "methods")
        + _row_sum(block, "sessionActor")
        + _row_sum(block, "effectAdmission")
        + _row_sum(block, "sessionPersistenceIo", "/ipc")
        + _row_sum(block, "statePersistence", "/ipc")
    )


def test_non_session_agent_work_is_instrumented_but_not_ipc_path(
    app: DaemonApplication,
) -> None:
    """(b) An Agent command sent straight from IPC is ``*/other``.

    It counts in ``instrumentedCpuMs`` (coverage) and NOT in
    ``ipcPathCpuMs``: the gap between the two totals is exactly its CPU.
    """

    assert "error" not in _ipc(app, "agent.create", {"name": "bob"})
    block = _stats_once_agent_recorded(app, "CreateAgentCommand/other")

    agent = block["agentActor"]
    assert set(agent) == {"CreateAgentCommand/other"}, agent
    other_ms = _row_sum(block, "agentActor", "/other")
    assert other_ms > 0
    assert block["instrumentedCpuMs"] == pytest.approx(
        _non_agent_ms(block) + other_ms, abs=0.01
    )
    assert block["ipcPathCpuMs"] == pytest.approx(
        _non_agent_ipc_ms(block), abs=0.01
    )
    assert block["instrumentedCpuMs"] - block["ipcPathCpuMs"] == pytest.approx(
        other_ms, abs=0.01
    )


def test_errors_are_broken_down_by_code_and_capped() -> None:
    # 2026-10-05: session.refresh showed 31 errors, all under 1 ms, and nothing
    # said whether they were fence rejections or overload.
    counters = CallCostCounters({"m"}, wall=True)
    counters.record("m", cpu_seconds=0.0, error=True, error_code="STALE_SESSION")
    counters.record("m", cpu_seconds=0.0, error=True, error_code="STALE_SESSION")
    counters.record("m", cpu_seconds=0.0, error=True, error_code="SESSION_SUPERSEDED")
    counters.record("m", cpu_seconds=0.0)
    row = counters.snapshot()["m"]
    assert row["errors"] == 3
    assert row["errorCodes"] == {"SESSION_SUPERSEDED": 1, "STALE_SESSION": 2}

    for index in range(40):
        counters.record("m", cpu_seconds=0.0, error=True, error_code=f"CODE_{index}")
    codes = counters.snapshot()["m"]["errorCodes"]
    assert len(codes) <= 17 and codes["other"] > 0


def test_ipc_errors_are_recorded_with_their_wire_code(app: DaemonApplication) -> None:
    reply = _ipc(app, "message.pending.list", {"from": "alice", "sessionRef": "session-1"})
    assert "error" in reply
    row = _stats(app)["methods"]["message.pending.list"]
    assert row["errorCodes"] == {reply["error"]["code"]: 1}


def test_a_key_without_errors_has_no_error_codes() -> None:
    counters = CallCostCounters({"m"}, wall=False)
    counters.record("m", cpu_seconds=0.001)
    assert "errorCodes" not in counters.snapshot()["m"]


def test_an_admission_refusal_is_counted_with_its_code(
    app: DaemonApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Closed:
        def start(self, method: str) -> None:
            return None

    monkeypatch.setattr(app, "_ipc_request_owner", _Closed())
    reply = _ipc(app, "ping", {})
    monkeypatch.undo()
    assert "error" in reply
    row = _stats(app)["methods"]["ping"]
    assert row["errorCodes"] == {reply["error"]["code"]: 1}


def test_an_uncoded_exception_is_counted_as_daemon_error(
    app: DaemonApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = app.handle

    def handle(method: str, params: dict[str, Any], **kwargs: Any) -> Any:
        if method == "ping":
            raise RuntimeError("no code attribute")
        return original(method, params, **kwargs)

    monkeypatch.setattr(app, "handle", handle)
    reply = _ipc(app, "ping", {})
    assert reply["error"]["code"] == "DAEMON_ERROR"
    assert _stats(app)["methods"]["ping"]["errorCodes"] == {"DAEMON_ERROR": 1}
