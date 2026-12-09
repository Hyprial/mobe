"""Resume preflight of a bound pi member (coordinator ruling, 2026-12-09).

pi given an unknown ``--session-id`` warns and begins a fresh session under
that id, so the post-start comparison cannot tell a cold start from a resume.
A member bound to a logical model keeps its pi sessions in the binding
root's ``sessions`` directory; the daemon must find the transcript there
before anything starts, as it already does for claude and codex.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _private_dirs,
    rig as rig,
)
from tests.support.model_binding import create_bound


def _learned_pi(app: Any, launcher: Any, session_ref: str) -> Any:
    create_bound(app, "foo", harness="pi", cwd=app.test_workspace)
    started = app.handle("agent.start", {"name": "foo", "harness": "pi", "cwd": app.test_workspace})
    assert started["ok"] is True
    launcher.launches[0][2].session_ref = session_ref
    app._harnesses.reconcile_session_refs()
    spec = next(spec for spec in app.desired_state.load().harnesses if spec.name == "foo")
    assert spec.harness == "pi" and spec.model_binding is not None
    assert spec.session_ref == session_ref
    return spec


def test_an_unknown_pi_session_is_refused_before_anything_starts(rig: Any) -> None:
    app, launcher = rig
    spec = _learned_pi(app, launcher, "sess-unknown")

    with pytest.raises(DaemonRequestError) as refused:
        app._require_resumable_session(spec, "sess-unknown")

    assert refused.value.code == "RESUME_SESSION_NOT_FOUND"
    assert len(launcher.launches) == 1


def test_a_pi_session_in_the_binding_root_is_resumable(rig: Any) -> None:
    app, launcher = rig
    spec = _learned_pi(app, launcher, "sess-known")
    sessions = launcher.session_root(spec) / "sessions"
    _private_dirs(sessions)
    transcript = sessions / "2026-12-09T00-00-00-000Z_sess-known.jsonl"
    transcript.write_text(json.dumps({"type": "session", "id": "sess-known"}) + "\n", encoding="utf-8")

    app._require_resumable_session(spec, "sess-known")
