"""The directory works only while a subscription wants agents frames (#1543)."""

from __future__ import annotations

import threading
import time

from mobe.core.app.application.messaging.subscription import start_agent_directory
from mobe.core.app.application.messaging.subscription.hub import SubscriptionHub
from mobe.core.app.composition.agent_directory import AgentDirectoryRevision
from tests.daemon.agent_directory.support import within
from tests.daemon.agent_directory.test_revision import Rows
from tests.support.golden.app import golden_daemon as golden_daemon


def subscribe(hub, agents=True, document=None):
    return hub.open(document=document, root=None, state=lambda: ("epoch", "serving"),
                    authorize=lambda: None, agents=agents)


def kinds(subscription, quiet=0.3):
    seen = []
    while (frame := subscription.next_frame(within(quiet))) is not None:
        seen.append(frame["result"]["type"])
    return seen


class Owner:
    def __init__(self):
        self.rows, self.hub, self.demands = Rows(), SubscriptionHub(), []
        self.revision = AgentDirectoryRevision(self.rows, self.hub, self.demands.append)

    def __enter__(self):
        self.revision.start()
        return self

    def __exit__(self, *_exc):
        if self.rows.gate is not None:
            self.rows.gate.set()
        assert self.revision.close(6)


def test_without_an_agents_subscription_nothing_is_ever_recomputed():
    with Owner() as owner, subscribe(owner.hub, agents=False):
        for _ in range(100):
            owner.revision.notice("a")
            owner.revision.notice()
        with owner.revision.batch():
            owner.revision.notice("a")
        assert owner.revision.flush()
        time.sleep(0.2)
        print("COUNT subscribers=0 notices=201 recomputes", owner.rows.reads)
        assert owner.rows.reads == 0 and owner.demands == []


def test_the_last_subscriber_closing_disarms_and_a_later_one_takes_a_new_baseline():
    with Owner() as owner:
        with subscribe(owner.hub), subscribe(owner.hub):
            assert owner.rows.reads == 1 and owner.demands == [True]
        assert owner.demands == [True, False]
        owner.rows.rows["a"]["model"] = "changed while nobody watched"
        owner.revision.notice("a")
        assert owner.revision.flush() and owner.rows.reads == 1
        with subscribe(owner.hub) as subscription:
            assert owner.rows.reads == 2
            assert kinds(subscription) == ["reset"]


def test_a_change_after_the_open_frame_is_never_absorbed_by_the_baseline():
    with Owner() as owner, subscribe(owner.hub) as subscription:
        owner.rows.rows["a"]["model"] = "other"
        owner.revision.notice("a")
        assert owner.revision.flush()
        assert kinds(subscription) == ["reset", "agents"]


def test_a_change_during_the_baseline_read_sends_a_frame():
    with Owner() as owner:
        owner.rows.gate, entered = threading.Event(), threading.Event()
        read = owner.revision._rows

        def stale(actors):
            row = {key: dict(value) for key, value in owner.rows.rows.items()}
            entered.set()
            read(actors)
            return row if actors is None else read(actors)

        owner.revision._rows = stale

        def change():
            assert entered.wait(5)
            owner.rows.rows["a"]["model"] = "other"
            owner.revision.notice("a")
            owner.rows.gate.set()

        threading.Thread(target=change).start()
        with subscribe(owner.hub) as subscription:
            assert kinds(subscription) == ["reset", "agents"]


def test_two_subscribers_opening_at_once_share_one_baseline():
    with Owner() as owner:
        owner.rows.gate = threading.Event()
        opened = []

        def run():
            with subscribe(owner.hub) as subscription:
                opened.append(kinds(subscription, 0.1))

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 5
        while sum(item.agents for item in owner.hub._active) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert opened == []
        owner.rows.gate.set()
        for thread in threads:
            thread.join(5)
        assert opened == [["reset"], ["reset"]]
        assert owner.rows.reads == 1 and owner.demands == [True, False]


def test_a_slow_baseline_stalls_no_other_stream_and_then_sends_one_frame_itself(monkeypatch):
    monkeypatch.setattr(AgentDirectoryRevision.demand, "__defaults__", (0.5,))
    with Owner() as owner, subscribe(owner.hub, agents=False, document="d") as history:
        assert kinds(history, 0.1) == ["reset"]
        owner.rows.gate, frames = threading.Event(), []

        def run():
            with subscribe(owner.hub) as subscription:
                frames.append(kinds(subscription, 0.1))
                owner.rows.gate.set()
                frames.append(kinds(subscription, 0.5))

        thread = threading.Thread(target=run)
        thread.start()
        while not any(item.agents for item in owner.hub._active):
            time.sleep(0.005)
        started = time.monotonic()
        owner.hub.history("d")
        assert history.next_frame(within(0.4))["result"]["type"] == "history"
        assert time.monotonic() - started < 0.4 and frames == []
        thread.join(5)
        assert frames == [["reset"], ["agents"]]


def test_the_baseline_wait_never_runs_inside_an_actor_turn(golden_daemon, tmp_path):
    app = golden_daemon().app
    app.agents.create("dir-probe", cwd=str(tmp_path))
    start_agent_directory(app)
    waits, original = [], app._agent_directory._lock.wait_for
    app._agent_directory._lock.wait_for = lambda *args: waits.append(threading.current_thread()) or original(*args)
    with subscribe(app._subscriptions):
        assert waits == [threading.current_thread()]
        assert app._agent_session_domains.agent._directory_deadline._demand
