"""E1: ``session.turn.refresh`` after the interactive session table is gone.

``session.turn.refresh`` is observation only: it never publishes ``turn.*``
business events and never reads, acknowledges or replies to an inbox row.

Decisions:
- S9 (layer 4): ``session.register``, ``session.heartbeat`` and the
  ``session.turn.started``/``ended`` reports were removed;
  ``session.turn.refresh`` stays.
- S9 layer F (2026-12-09): the interactive_sessions table, the session actor
  command that made a row current and the carrier turn ledgers are deleted.
  The applied branch, the producer-epoch and contact-gap cases and the
  run-state publication cases pinned that removed path and were deleted with
  it (with ``test_fence_resets.py`` and the applied cases of
  ``test_retired_producers.py``).  What stays is pinned here: the request
  catalog entry, the member session fence, the schema validation, and the
  refusal a fenced, valid refresh now always receives.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.kernel import DaemonRequestError
from tests.daemon.harnesses.carrier.turns.support import (
    A_NAME,
    _TurnApp,
)
from tests.support.members import bring_member_online

SESSION = "session-1"
CAPABILITIES = {
    "wholeSessionTurns": True,
    "preparation": True,
    "permissionWait": False,
    "producerActivity": False,
}


def _app(tmp_path: Path) -> _TurnApp:
    return _TurnApp(tmp_path, {"now": 5_000})


def _refresh(
    app: _TurnApp,
    *,
    session_ref: str = SESSION,
    **extra: object,
) -> dict[str, object]:
    params: dict[str, object] = {
        "actor": A_NAME,
        "sessionRef": session_ref,
        "schemaVersion": 1,
        "producerEpoch": "boot-1",
        "daemonEpoch": app.app.epoch,
        "seq": 0,
        "openRuns": [],
        "capabilities": dict(CAPABILITIES),
        **extra,
    }
    return app.app.handle("session.turn.refresh", params)


def test_the_refresh_is_served_by_the_declared_request_catalog() -> None:
    """R3: the method is a declared MethodSpec, never a legacy router branch."""

    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    binding = METHOD_REGISTRY.get("session.turn.refresh")
    assert binding is not None
    assert binding.spec.mutates is False
    assert binding.spec.retry == "safe"
    assert binding.spec.idempotency is not None


def test_a_ref_no_member_serves_is_stale(tmp_path: Path) -> None:
    app = _app(tmp_path)
    try:
        with pytest.raises(DaemonRequestError) as unregistered:
            _refresh(app)
        assert unregistered.value.code == "STALE_SESSION"

        bring_member_online(app.app, A_NAME, "session-2", create=False)
        with pytest.raises(DaemonRequestError) as other:
            _refresh(app, session_ref=SESSION)
        assert other.value.code == "STALE_SESSION"
    finally:
        app.close()


def test_an_undeclared_key_is_rejected_before_the_handler(tmp_path: Path) -> None:
    app = _app(tmp_path)
    try:
        bring_member_online(app.app, A_NAME, SESSION, create=False)
        with pytest.raises(DaemonRequestError) as rejected:
            _refresh(app, unexpected="not-in-schema")
        assert rejected.value.code == "INVALID_ARGUMENT"
    finally:
        app.close()


def test_a_fenced_valid_refresh_is_refused(tmp_path: Path) -> None:
    """The member's current ref passes the fence and the validation, and the
    refresh is still refused: no interactive session row can receive it."""

    app = _app(tmp_path)
    try:
        bring_member_online(app.app, A_NAME, SESSION, create=False)
        with pytest.raises(DaemonRequestError) as refused:
            _refresh(app)
        assert refused.value.code == "INVALID_ARGUMENT"
        assert "current interactive session" in str(refused.value)
    finally:
        app.close()
