"""The revision on a real daemon: read time alone never sends a frame, activity time does (#1543)."""

from __future__ import annotations

import threading

from mobe.core.app.application.messaging.subscription import start_agent_directory
from mobe.core.domain.cells.kinds.agent.registry._records import AGENT_ACTIVITY_WRITE_INTERVAL_MS
from tests.daemon.agent_directory.support import directory
from tests.support.golden.app import close_golden_daemon, golden_daemon as golden_daemon


def _workers() -> int:
    return sum(thread.name == "agent-directory-revision" for thread in threading.enumerate())


def test_advancing_time_with_no_write_sends_no_frame(golden_daemon, tmp_path):
    daemon = golden_daemon()
    agent = daemon.app.agents.create("dir-probe", cwd=str(tmp_path))
    daemon.app._agent_liveness.bind(agent.uri, harness="claude", runtime="interactive", session_id="s1")
    with directory(daemon.app) as frames:
        daemon.clock.advance(5_000)
        daemon.app._agent_directory.notice()
        daemon.app._agent_directory.notice(agent.actor)
        assert frames.count() == 0


def test_a_recorded_activity_time_sends_exactly_one_frame(golden_daemon, tmp_path):
    daemon = golden_daemon()
    agent = daemon.app.agents.create("dir-probe", cwd=str(tmp_path))
    daemon.app.agents.record_activity(agent.actor)
    with directory(daemon.app) as frames:
        daemon.clock.advance(AGENT_ACTIVITY_WRITE_INTERVAL_MS + 1)
        assert daemon.app.agents.record_activity(agent.actor) is True
        assert frames.count() == 1


def test_a_notice_settles_and_the_reader_does_not_feed_itself(golden_daemon, tmp_path):
    daemon = golden_daemon()
    agent = daemon.app.agents.create("dir-probe", cwd=str(tmp_path))
    with directory(daemon.app) as frames:
        reads = []
        rows = daemon.app._agent_directory._rows
        daemon.app._agent_directory._rows = lambda actors: reads.append(actors) or rows(actors)
        daemon.app._agent_directory.notice()
        daemon.app._agent_directory.notice(agent.actor)
        assert frames.count() == 0
        settled = len(reads)
        assert frames.count(quiet=1.0) == 0
        assert len(reads) == settled <= 2


def test_daemon_close_stops_the_worker(golden_daemon):
    daemon = golden_daemon()
    start_agent_directory(daemon.app)
    assert daemon.app._agent_directory._thread.is_alive()
    before = _workers()
    close_golden_daemon(daemon.app)
    assert _workers() == before - 1
    assert not daemon.app._agent_directory._thread.is_alive()


def test_restore_completion_starts_the_owner_once(golden_daemon, monkeypatch):
    app = golden_daemon().app
    for name in ("_restore_adapters", "_restore_harnesses", "_restore_provider_auth",
                 "_start_maintenance_scheduler", "_start_held_reminder"):
        monkeypatch.setattr(app, name, lambda: None)
    assert getattr(app, "_agent_directory", None) is None
    app._open_gate_then_restore(lambda operation, _phase: operation())
    owner = app._agent_directory
    assert owner._thread.is_alive()
    start_agent_directory(app)
    assert app._agent_directory is owner
