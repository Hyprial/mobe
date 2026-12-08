"""E1: a session-fenced current-run refresh replaces stale turn observation.

``session.turn.refresh`` is observation only.  It is fenced exactly like the
turn boundary reports, it never publishes ``turn.*`` business events, and it
never reads, acknowledges or replies to an inbox row.  The daemon receipt
clock stays authoritative; producer elapsed time is provenance, not a start
authority.

Decisions:
- S9 (layer 4): ``session.register``, ``session.heartbeat`` and the
  ``session.turn.started``/``ended`` reports were removed;
  ``session.turn.refresh`` stays.  Its fence, schema validation and
  request-catalog entry are pinned on a persisted legacy session row
  (``_persisted``: the row an older daemon wrote, plus its interactive Agent
  binding), the only kind of session the refresh handler still serves; a
  member fails ``_require_current_interactive_session``.
- Tests that needed an IPC-opened turn, a heartbeat, ``_record_carrier_turn_started``
  or a register-time generation change pinned removed behaviour and were
  deleted with it.
- Tests that need an *applied* refresh make the session current for this
  daemon epoch through ``_register``: it sends the session actor the
  ``RegisterSessionCommand`` the removed ``session.register`` IPC sent, with
  the same parameters (coordinator ruling, S9-A layer 4).  No live client
  sends that command after this layer, so the applied branch of
  ``session.turn.refresh`` is reachable only from tests; layer B decides
  whether it stays.  Their assertions are unchanged.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from uuid import uuid4

from mobe.core.app.operations.session_ports import RegisterSessionCommand
from mobe.core.runtime.agent.desired_state import InteractiveSession
from mobe.kernel import CHANNEL_PROTOCOL_VERSION, DaemonRequestError
from tests.daemon.harnesses.carrier.turns.support import (
    A_NAME,
    _TurnApp,
)

SESSION = "session-1"
CAPABILITIES = {
    "wholeSessionTurns": True,
    "preparation": True,
    "permissionWait": False,
    "producerActivity": False,
}
LEASE = "lease-0123456789012345678901234567890123"


def _app(tmp_path: Path, clock: dict[str, int]) -> _TurnApp:
    return _TurnApp(tmp_path, clock)


def _register(
    app: _TurnApp,
    *,
    session_ref: str = SESSION,
    source: str = "pi-extension",
    runtime: str = "pi_interactive",
    lease: str | None = None,
) -> None:
    app.app._call_session(
        RegisterSessionCommand(
            correlation_id=f"session:register:{uuid4().hex}",
            actor=app.a_uri,
            cwd="/work",
            command=("test",),
            source=source,
            session_ref=session_ref,
            runtime=runtime,
            channel_confirmed=True,
            channel_protocol_version=(
                None if lease is None else CHANNEL_PROTOCOL_VERSION
            ),
            channel_lease_token=lease,
        )
    )


def _persisted(app: _TurnApp, *, session_ref: str = SESSION) -> None:
    app.app.desired_state.register_interactive(
        InteractiveSession(
            actor=app.a_uri,
            cwd="/work",
            command=("test",),
            source="pi-extension",
            session_ref=session_ref,
            runtime="pi_interactive",
            channel_confirmed=True,
        )
    )
    app.app._agent_session_domains.session.reload_committed_sessions()
    app.app._agent_liveness.bind(
        app.a_uri, harness="pi", runtime="interactive", session_id=session_ref
    )


def _refresh(
    app: _TurnApp,
    *,
    open_runs: list[dict[str, object]] | None = None,
    capabilities: dict[str, bool] | None = None,
    session_ref: str = SESSION,
    seq: int = 0,
    producer_epoch: str = "boot-1",
    lease: str | None = None,
    **extra: object,
) -> dict[str, object]:
    params: dict[str, object] = {
        "actor": A_NAME,
        "sessionRef": session_ref,
        "schemaVersion": 1,
        "producerEpoch": producer_epoch,
        "daemonEpoch": app.app.epoch,
        "seq": seq,
        "openRuns": list(open_runs or ()),
        "capabilities": dict(capabilities or CAPABILITIES),
        **extra,
    }
    if lease is not None:
        params["channelLeaseToken"] = lease
    return app.app.handle("session.turn.refresh", params)


def _facts(app: _TurnApp):
    rows = app.app._cell_interactive_facts()
    assert len(rows) == 1, rows
    return next(iter(rows.values()))


def _published(app: _TurnApp, *, monotonic_ms: int | None = None) -> dict:
    # Elapsed age is measured on the daemon monotonic clock, never wall time.
    monotonic_ms = (
        time.monotonic_ns() // 1_000_000 if monotonic_ms is None else monotonic_ms
    )
    rows = app.app._agent_session_domains.cells.run_states(
        app.app._cell_interactive_facts(), {}, now_ms=monotonic_ms,
        monotonic_ms=monotonic_ms,
    )
    assert app.a_uri in rows, rows
    return rows[app.a_uri]


def test_refresh_is_versioned_and_bounded(tmp_path: Path) -> None:
    app = _app(tmp_path, {"now": 5_000})
    try:
        _persisted(app)
        with pytest.raises(DaemonRequestError) as version:
            _refresh(app, schemaVersion=2)
        assert version.value.code == "INVALID_ARGUMENT"
        with pytest.raises(DaemonRequestError):
            _refresh(app, openRuns=[{"reportId": "r", "phase": "thinking"}])
        with pytest.raises(DaemonRequestError):
            _refresh(app, openRuns=[{"reportId": "r" * 129, "phase": "executing"}])
        with pytest.raises(DaemonRequestError):
            _refresh(app, openRuns=[{"reportId": f"r{i}", "phase": "prepared"} for i in range(65)])
        with pytest.raises(DaemonRequestError):
            _refresh(app, capabilities={"wholeSessionTurns": True})
        with pytest.raises(DaemonRequestError) as epoch:
            _refresh(app, producerEpoch="")
        assert epoch.value.code == "INVALID_ARGUMENT"
        # A malformed diagnostic never changes the observable run state.
        assert _facts(app).known is False
    finally:
        app.close()


def test_initial_idle_refresh_is_current_instead_of_unknown(tmp_path: Path) -> None:
    app = _app(tmp_path, {"now": 5_000})
    try:
        _register(app)
        answer = _refresh(app)
        assert answer["ok"] is True
        assert answer["schemaVersion"] == 1
        assert answer["applied"] is True
        facts = _facts(app)
        assert (facts.known, facts.running, facts.open_count) == (True, True, 0)
        assert facts.scope == "whole-session"
        row = _published(app)
        assert row["state"] == "idle"
        assert row["reason"] == "no-open-turn"
        assert row["certainty"] == "observed"
        assert row["coverage"]["turnBoundaries"] is True
        assert row["turnAgeMs"] is None
    finally:
        app.close()


def test_refresh_without_capability_negotiation_stays_partial(tmp_path: Path) -> None:
    app = _app(tmp_path, {"now": 5_000})
    try:
        _register(app)
        _refresh(app, capabilities={**CAPABILITIES, "wholeSessionTurns": False})
        row = _published(app)
        assert row["scope"] == "carrier-deliveries"
        assert row["state"] == "unknown"
        assert row["reason"] == "partial-turn-coverage"
    finally:
        app.close()


def test_refresh_elapsed_is_provenance_for_the_age(tmp_path: Path) -> None:
    now_ms = int(time.time() * 1_000)
    app = _app(tmp_path, {"now": now_ms})
    try:
        _register(app)
        _refresh(
            app,
            open_runs=[
                {"reportId": "s1", "phase": "executing", "elapsedMs": 120_000}
            ],
        )
        facts = _facts(app)
        assert facts.open_count == 1
        assert facts.since_ms == now_ms - 120_000
        row = _published(app)
        assert row["state"] == "in-turn"
        assert 120_000 <= row["turnAgeMs"] < 121_000
        assert row["sinceMs"] == now_ms - 120_000
    finally:
        app.close()


def test_queued_preparation_is_an_open_run(tmp_path: Path) -> None:
    app = _app(tmp_path, {"now": 5_000})
    try:
        _register(app)
        _refresh(app, open_runs=[{"reportId": "p1", "phase": "prepared"}])
        assert _facts(app).open_count == 1
        row = _published(app)
        assert row["state"] == "in-turn"
        assert row["reason"] == "turn-open"
    finally:
        app.close()


def test_duplicate_and_stale_refresh_cannot_rewrite_current_state(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path, {"now": 5_000})
    try:
        _register(app)
        assert _refresh(app, open_runs=[{"reportId": "s1", "phase": "executing"}], seq=5)["applied"] is True
        assert _facts(app).open_count == 1

        duplicate = _refresh(app, seq=5)
        assert duplicate["applied"] is False
        assert _facts(app).open_count == 1

        stale = _refresh(app, seq=4)
        assert stale["applied"] is False
        assert _facts(app).open_count == 1

        newer = _refresh(app, seq=6)
        assert newer["applied"] is True
        assert _facts(app).open_count == 0

        # A carrier restart is a new producer epoch: its sequence restarts.
        after_restart = _refresh(
            app,
            producer_epoch="boot-2",
            seq=0,
            open_runs=[{"reportId": "s2", "phase": "executing"}],
        )
        assert after_restart["applied"] is True
        assert _facts(app).open_count == 1
    finally:
        app.close()


def test_refresh_is_fenced_exactly_like_turn_reports(tmp_path: Path) -> None:
    app = _app(tmp_path, {"now": 5_000})
    try:
        with pytest.raises(DaemonRequestError) as unregistered:
            _refresh(app)
        assert unregistered.value.code == "STALE_SESSION"

        _persisted(app, session_ref=SESSION)
        with pytest.raises(DaemonRequestError) as superseded:
            _refresh(app, session_ref="session-gone")
        assert superseded.value.code == "SESSION_SUPERSEDED"

        _persisted(app, session_ref="session-2")
        with pytest.raises(DaemonRequestError):
            _refresh(app, session_ref=SESSION)
    finally:
        app.close()


def test_an_old_channel_lease_cannot_publish_run_state(tmp_path: Path) -> None:
    app = _app(tmp_path, {"now": 5_000})
    try:
        _register(
            app,
            source="claude-channel",
            runtime="claude_interactive",
            lease=LEASE,
        )
        assert _refresh(
            app,
            lease=LEASE,
            open_runs=[{"reportId": "c1", "phase": "executing"}],
        )["applied"] is True
        assert _facts(app).open_count == 1

        with pytest.raises(DaemonRequestError) as wrong:
            _refresh(app, lease=LEASE[::-1])
        assert wrong.value.code == "INVALID_CHANNEL_LEASE"
        with pytest.raises(DaemonRequestError):
            _refresh(app)
        assert _facts(app).open_count == 1
    finally:
        app.close()


def _open_contact_gap(app: _TurnApp, session_ref: str = SESSION) -> None:
    """Make the session owner itself record a real missed-lease gap."""

    from mobe.kernel import CHANNEL_LIVENESS_TTL_SECONDS

    session = app.app._agent_session_domains.session
    now_ms = session._clock_ms()
    runtime = session._runtime_projection
    runtime.register(
        app.a_uri,
        session_ref,
        now_ms - int(CHANNEL_LIVENESS_TTL_SECONDS * 1_000) - 1,
        confirmed=True,
    )
    runtime.register(app.a_uri, session_ref, now_ms, confirmed=True)
    assert app.app._agent_session_domains.session.read_runtime(app.a_uri).observation_gap


def test_current_refresh_acknowledges_a_recovered_contact_gap(tmp_path: Path) -> None:
    app = _app(tmp_path, {"now": 5_000})
    try:
        _register(app)
        _open_contact_gap(app)
        assert _facts(app).known is False
        assert _facts(app).resync_required is True

        answer = _refresh(app)
        assert answer["applied"] is True
        assert answer["observationGapCleared"] is True
        facts = _facts(app)
        assert (facts.known, facts.resync_required, facts.open_count) == (True, False, 0)
        assert _published(app)["state"] == "idle"
    finally:
        app.close()


@pytest.mark.parametrize("existing_gap", [False, True])
def test_refresh_cannot_acknowledge_a_gap_created_during_admission(
    tmp_path: Path, monkeypatch, existing_gap: bool,
) -> None:
    app = _app(tmp_path, {"now": 5_000})
    try:
        _register(app)
        if existing_gap:
            _open_contact_gap(app)
        record = app.app._record_carrier_turn_refresh

        def race(*args, **kwargs):
            result = record(*args, **kwargs)
            _open_contact_gap(app)
            return result

        monkeypatch.setattr(app.app, "_record_carrier_turn_refresh", race)
        answer = _refresh(app, seq=5)
        assert answer["applied"] is True
        assert answer["observationGapCleared"] is False
        assert not _facts(app).known
        monkeypatch.setattr(app.app, "_record_carrier_turn_refresh", record)
        assert not _refresh(app, seq=5)["observationGapCleared"]
        assert _refresh(app, seq=6)["observationGapCleared"]
        assert _facts(app).known
    finally:
        app.close()


def test_the_refresh_is_served_by_the_declared_request_catalog(tmp_path: Path) -> None:
    """R3: the method is a declared MethodSpec, never a legacy router branch."""

    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    assert "session.turn.refresh" in METHOD_REGISTRY
    binding = METHOD_REGISTRY.get("session.turn.refresh")
    assert binding is not None
    assert binding.spec.mutates is False
    assert binding.spec.retry == "safe"
    assert binding.spec.idempotency is not None

    app = _app(tmp_path, {"now": 5_000})
    try:
        _persisted(app)
        # The registry validates params before the handler: an undeclared key
        # can never reach the observation path.
        with pytest.raises(DaemonRequestError) as rejected:
            _refresh(app, unexpected="not-in-schema")
        assert rejected.value.code == "INVALID_ARGUMENT"
        assert _facts(app).known is False
    finally:
        app.close()
