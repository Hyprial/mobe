"""E1e: reviewer replay probes plus fence ownership and restart regressions.

Decisions:
- S9 (layer 4): the same-mount contact probes over ``session.refresh``,
  ``session.heartbeat`` and ``session.register``, the re-register, restart
  re-register and ``session.unregister`` probes, and the probes driving the
  deleted ``_reset_interactive_turn_stats`` or the removed
  ``session.turn.*`` reports pinned removed behaviour and were deleted.
- The missing-daemon-epoch probe runs on a persisted legacy session row
  (``_persisted``), the session kind ``session.turn.refresh`` still serves.
- The mount-advancement audit needs an applied refresh; ``_register`` makes
  the session current through the session actor's ``RegisterSessionCommand``
  (see ``test_turn_refresh.py``), with assertions unchanged.
"""

from tests.daemon.harnesses.carrier.turns.test_turn_refresh import (
    SESSION,
    _app,
    _facts,
    _open_contact_gap,
    _persisted,
    _refresh,
    _register,
)


def test_only_identity_mount_advancement_emits_fence_audit(tmp_path, monkeypatch):
    app = _app(tmp_path, {"now": 5000})
    events = []
    original = app.app._log

    def observe(level, component, event, **fields):
        if event == "observation.mount.advanced":
            events.append(fields)
        original(level, component, event, **fields)

    monkeypatch.setattr(app.app, "_log", observe)
    try:
        _register(app)
        _refresh(app)
        _register(app)
        _refresh(app, seq=1)
        assert len(events) == 1
        assert set(events[0]) == {"actor", "bindingRevision", "daemonEpoch"}
        assert events[0]["daemonEpoch"] == app.app.epoch
        _register(app, session_ref="replacement")
        assert not _facts(app).known
        assert len(events) == 1
        _refresh(app, session_ref="replacement")
        assert len(events) == 2
        assert events[1]["bindingRevision"] > events[0]["bindingRevision"]
    finally:
        app.close()


def test_missing_daemon_epoch_cannot_acknowledge_gap(tmp_path):
    from tests.daemon.harnesses.carrier.turns.test_turn_refresh import CAPABILITIES

    app = _app(tmp_path, {"now": 5000})
    try:
        _persisted(app)
        _open_contact_gap(app)
        answer = app.app.handle("session.turn.refresh", {
            "actor": app.a_uri, "sessionRef": SESSION, "schemaVersion": 1,
            "producerEpoch": "boot-A", "seq": 0, "openRuns": [],
            "capabilities": CAPABILITIES,
        })
        assert answer["rejectionReason"] == "stale_daemon_epoch"
        assert not answer["applied"] and not answer["observationGapCleared"]
        assert not _facts(app).known
    finally:
        app.close()
