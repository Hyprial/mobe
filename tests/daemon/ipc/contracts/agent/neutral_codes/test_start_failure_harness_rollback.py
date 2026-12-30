"""A8 holds when a resume's rollback fails: the neutral code still carries its harness.

Decision record (A8 contract surface zeroing, 2026-12-03; S4 merge review 2026-12-03)
- A start-with-resume that the lifecycle funnel refuses first restores the
  Agent from the snapshot the create returned.  When a concurrent write makes
  that restoration fail, the caller receives the original code with
  ``restoreError`` added (``rollback.restore_agent``).
- The independent review of the S4 merge found that this second raise
  replaced the wrapped error with the bare one, so a neutral harness code
  arrived without ``data.harness`` whenever the rollback failed.
- This file locks both neutral codes on that path: the code, ``harness``, the
  ``lastError`` of the refusal and ``restoreError.code`` are all present at
  the application's ``handle`` boundary.  A neutral code names no harness, so
  one harness serves both; Pi is used because its resume precondition is a
  transcript file the test can write.
- The neutral codes are written as literals for the reason given in
  ``test_start_failure_harness.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.daemon.cells.runtime.cell_runtime_support import uid_for
from tests.support.members.model_binding import (
    bind_launch,
    bound_session_root,
    configure_cells,
    write_bound_session,
)
from tests.support.runtime._tmp import short_tmp_path as short_tmp_path

NEUTRAL_CREDENTIAL_MISSING = "HARNESS_CREDENTIAL_MISSING"
NEUTRAL_LAUNCH_UNTRUSTED = "HARNESS_LAUNCH_UNTRUSTED"

_HARNESS_BINARIES = frozenset({"claude", "pi", "codex", "agy"})


class _StubHarnesses:
    def status(self):
        return ()

    def session_refs(self):
        return {}


def _application(root: Path):
    from mobe.core.app.application import DaemonApplication
    from mobe.core.app.daemon_wiring import daemon_dependencies

    app = DaemonApplication(
        state_dir=root,
        socket_path=root / "d.sock",
        owner="inventory-owner",
        user_id=uid_for("user:inventory-owner"),
        node_id="inventory-node",
        **daemon_dependencies(),
    )
    app._inbox = type("_Unused", (), {})()  # type: ignore[assignment]
    app._harnesses = _StubHarnesses()  # type: ignore[assignment]
    app._presence = type("_Unused", (), {})()  # type: ignore[assignment]
    return app


@pytest.fixture
def app(monkeypatch, tmp_path):
    import shutil as shutil_module

    real_which = shutil_module.which
    monkeypatch.setattr(
        shutil_module,
        "which",
        lambda name, *args, **kwargs: (
            f"/fake/bin/{name}"
            if name in _HARNESS_BINARIES
            else real_which(name, *args, **kwargs)
        ),
    )
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    application = _application(state_dir)
    try:
        assert configure_cells(application, monkeypatch) is not None
        yield application
    finally:
        application._close()
        application._close_home_lease()


@pytest.mark.parametrize("code", [NEUTRAL_LAUNCH_UNTRUSTED, NEUTRAL_CREDENTIAL_MISSING])
def test_neutral_code_keeps_its_harness_when_the_resume_rollback_fails(
    app, monkeypatch, tmp_path, code
) -> None:
    before = app.agents.create("worker", model="prior")
    spec = bind_launch(
        app,
        HarnessLaunchSpec(
            "pi", before.actor, False, cwd=str(tmp_path), session_ref="session-1", status="stopped"
        ),
    )
    app.desired_state.upsert_harness(spec)
    write_bound_session(bound_session_root(app, spec), "pi", "session-1", tmp_path)

    def refuse(_method, params, **_fence):
        app.agents.rename(before.actor, "newer-name")
        raise DaemonRequestError(
            code, "fixture refusal", {"lastError": "fixture last error"}
        )

    monkeypatch.setattr(app, "_ipc_lifecycle_start", refuse)
    with pytest.raises(DaemonRequestError) as refused:
        app.handle(
            "agent.start",
            {
                "name": before.actor,
                "harness": "pi",
                "cwd": str(tmp_path),
                "sessionRef": "session-1",
            },
        )
    error = refused.value
    assert error.code == code
    assert error.data["harness"] == "pi"
    assert error.data["lastError"] == "fixture last error"
    assert error.data["restoreError"]["code"] == "RESUME_AGENT_RESTORE_FAILED"
    assert app.agents.current(before.actor).display_name == "newer-name"


def test_failed_resume_restores_the_directory_a_plain_start_would_keep(
    app, monkeypatch, tmp_path
) -> None:
    """The ``cwd`` contract: a plain start keeps its selection, a resume undoes it."""
    old = tmp_path / "old"
    new = tmp_path / "new"
    old.mkdir()
    new.mkdir()
    before = app.agents.create("worker", cwd=str(old))
    spec = bind_launch(
        app,
        HarnessLaunchSpec(
            "pi", before.actor, False, cwd=str(old), session_ref="session-1", status="stopped"
        ),
    )
    app.desired_state.upsert_harness(spec)
    write_bound_session(bound_session_root(app, spec), "pi", "session-1", new)
    seen = []

    def refuse(_method, params, **_fence):
        seen.append(app.agents.current(before.actor).cwd)
        raise DaemonRequestError(
            NEUTRAL_LAUNCH_UNTRUSTED, "fixture refusal", {"lastError": "fixture"}
        )

    monkeypatch.setattr(app, "_ipc_lifecycle_start", refuse)
    with pytest.raises(DaemonRequestError) as refused:
        app.handle(
            "agent.start",
            {
                "name": before.actor,
                "harness": "pi",
                "cwd": str(new),
                "sessionRef": "session-1",
            },
        )
    assert refused.value.code == NEUTRAL_LAUNCH_UNTRUSTED
    assert seen == [str(new)]
    assert "restoreError" not in (refused.value.data or {})
    assert app.agents.current(before.actor).cwd == str(old)
