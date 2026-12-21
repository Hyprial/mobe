"""Heartbeat expiry, revival and idle quiescence on real daemon owners (#1543)."""

from __future__ import annotations

import dataclasses
import time

from mobe.core.app.composition.agent_directory import _row_digest
from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.app.processes.process_owner import own_process
from tests.daemon.agent_directory.support import directory
from tests.daemon.cells.observability.mount.test_mount import composed as composed, registered, settle


def status(app, actor):
    return app._agent_directory_rows(frozenset({actor}))[actor]["status"]


def test_expiry_and_revival_send_exactly_one_frame_each_on_the_real_engine(composed):
    app = composed[0]
    agent = app.agents.create("dir-probe")
    liveness = app._agent_session_domains.agent._liveness
    liveness.ttl_seconds = 1.0
    app._agent_liveness.bind(agent.uri, harness="claude", runtime="interactive", session_id="s1")
    with directory(app) as frames:
        deadline = time.monotonic() + 5
        while liveness.heartbeat_fresh(agent.uri) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert frames.count() == 1 and status(app, agent.actor) == "offline"
        liveness.ttl_seconds = 30.0
        liveness._heartbeats[agent.uri] -= 60
        app._agent_liveness.touch(agent.uri)
        assert frames.count() == 1 and status(app, agent.actor) == "online"
        app._agent_liveness.touch(agent.uri)
        assert frames.count() == 0


def test_a_first_heartbeat_after_absence_sends_exactly_one_frame(composed):
    app = composed[0]
    agent = app.agents.create("dir-probe")
    app._agent_liveness.bind(agent.uri, harness="claude", runtime="interactive", session_id="s1")
    app._agent_session_domains.agent._liveness._heartbeats.pop(agent.uri)
    with directory(app) as frames:
        app._agent_liveness.touch(agent.uri)
        assert frames.count() == 1 and status(app, agent.actor) == "online"


def test_an_idle_worker_with_steady_polls_sends_no_notice_and_no_frame(composed):
    app, launcher, harness, _transport, _delivery, spec = composed
    settle(app, LifecycleOperation.create("create", registered(app, spec)))
    with directory(app) as frames:
        frames.count(quiet=1.0)
        reads, rows = [], app._agent_directory._rows
        app._agent_directory._rows = lambda actors: reads.append(actors) or rows(actors)
        process = harness._records["pi:worker"].process
        until = time.monotonic() + 2
        while time.monotonic() < until:
            process.observe_facts()
            time.sleep(0.1)
        app._state_persistence._desired_store.load()
        assert frames.count() == 0
        assert reads == []


def test_polls_notice_only_real_changes_and_resumed_contact(actor_host):
    class Process:
        pid = None
        running = True

    notices = []
    owner = own_process(Process(), actor_host=actor_host, actor="a", directory_notice=notices.append)
    for _ in range(3):
        owner.observe_facts()
    assert notices == []
    owner._facts = owner._facts.__class__(**{
        **{name: getattr(owner._facts, name) for name in owner._facts.__dataclass_fields__},
        "run_observed_monotonic_ms": owner._facts.run_observed_monotonic_ms - 6_000,
    })
    owner.observe_facts()
    assert notices == ["a"]


def test_a_uri_notice_finds_its_agent_and_an_unknown_name_rereads_everything(composed):
    app = composed[0]
    agent = app.agents.create("dir-probe")
    with directory(app) as frames:
        app._agent_directory._digests[agent.actor] = "stale"
        app._agent_directory.notice(agent.uri)
        assert frames.count() == 1
        app._agent_directory._digests["gone"] = "stale"
        app._agent_directory.notice("agent:owner:node:gone")
        assert frames.count() == 1 and "gone" not in app._agent_directory._digests


def test_polls_notice_a_first_activity_and_a_quiet_flip_but_not_streaming_progress(actor_host):
    from mobe.core.runtime.ports.interface import RunFacts

    class Process:
        pid = None
        running = True
        facts = RunFacts(known=True, running=True, open_count=1, activity_supported=True)

        def read_run_facts(self):
            return self.facts

    process, notices = Process(), []
    owner = own_process(process, actor_host=actor_host, actor="a", directory_notice=notices.append)
    owner.observe_facts()
    notices.clear()
    for changes, expected in (({"last_activity_at_ms": 1}, 1), ({"last_activity_at_ms": 2}, 0),
                              ({"last_activity_at_ms": 3}, 0), ({"quiet": True}, 1), ({"quiet": False}, 1)):
        process.facts = dataclasses.replace(process.facts, **changes)
        owner.observe_facts()
        assert len(notices) == expected, changes
        notices.clear()


def test_the_row_digest_keeps_whether_there_was_activity_but_not_when():
    digest = lambda at: _row_digest({"runState": {"lastActivityAtMs": at}, "lastActiveAtMs": 5})  # noqa: E731
    assert digest(1) == digest(2) != digest(None)
    assert _row_digest({"lastActiveAtMs": 5}) != _row_digest({"lastActiveAtMs": 6})


def test_steady_polls_past_the_contact_window_reread_nothing(composed):
    app, _launcher, harness, _transport, _delivery, spec = composed
    settle(app, LifecycleOperation.create("create", registered(app, spec)))
    app._agent_session_domains.agent._liveness._heartbeats.clear()
    with directory(app) as frames:
        frames.count(quiet=1.0)
        deadline = app._agent_session_domains.agent._directory_deadline
        assert deadline._contacts, "the managed worker's contact is not tracked"
        reads, rows = [], app._agent_directory._rows
        app._agent_directory._rows = lambda actors: reads.append(actors) or rows(actors)
        armed, until = deadline._token, time.monotonic() + 11
        while time.monotonic() < until:
            harness._records["pi:worker"].process.observe_facts()
            time.sleep(0.25)
        assert frames.count() == 0
        assert reads == []
        assert 1 <= deadline._token - armed <= 3
