"""The single directory timer with a fake clock and fake timers (#1543, design §A.3)."""

from __future__ import annotations

import pytest

from mobe.core.domain.cells.kinds.agent.state.directory_deadline import AgentRowDeadlinesCommand, DirectoryDeadline
from mobe.core.domain.cells.kinds.agent.state.liveness import AgentLiveness
from mobe.core.domain.cells.observability.model import RunFacts
from mobe.core.domain.cells.observability.policy import RunPolicy
from mobe.core.domain.cells.observability.reducer import derive_run_state, next_transition_ms


class World:
    """A clock, one actor mailbox and its engine timers."""

    def __init__(self):
        self.now, self.timers, self.notices, self.sent = 100.0, {}, [], 0
        self.polled, self.known = {}, set()
        self.liveness = AgentLiveness(node_id="n", clock=lambda: self.now)
        self.deadline = DirectoryDeadline(self.liveness, lambda: self.now)
        self.deadline.watch(self, "handle", lambda actor=None: self.notices.append(actor), self.left)
        self.deadline.demand(True)

    def send_after(self, _handle, delay, command):
        self.sent += 1
        self.timers[str(self.sent)] = (self.now + delay, command)
        return str(self.sent)

    def cancel_after(self, timer_id):
        return self.timers.pop(timer_id, None) is not None

    def touch(self, actor):
        self.liveness.touch(actor)
        for revived in self.liveness.take_revived():
            self.deadline.touched(revived)

    def left(self, source):
        return max(0, round((self.polled[source] + 5 - self.now) * 1000))

    def rows(self, full=False, contacts=(), listed=None, **delays):
        rows = {actor: (delay, None) for actor, delay in delays.items()}
        rows.update({actor: (None, (actor, self.left(actor))) for actor in contacts})
        listed = frozenset(rows if listed is None else listed) | (self.known if listed is None else set())
        self.known = set(listed)
        assert self.deadline.receive(AgentRowDeadlinesCommand(rows, listed, full=full))

    def advance(self, seconds):
        until = self.now + seconds
        while self.timers:
            timer_id, (at, command) = min(self.timers.items(), key=lambda item: item[1][0])
            if at > until:
                break
            del self.timers[timer_id]
            self.now = max(self.now, at)
            self.deadline.receive(command)
        self.now = until


@pytest.fixture
def world():
    return World()


def test_crossing_the_ttl_reports_once_and_leaves_no_timer(world):
    world.touch("a")
    world.advance(11.9)
    assert world.notices == [] and len(world.timers) == 1
    world.advance(0.2)
    assert world.notices == ["a"] and world.timers == {}
    world.advance(60)
    assert world.notices == ["a"]


def test_a_touch_before_the_ttl_moves_the_deadline_without_a_report(world):
    world.touch("a")
    for _ in range(10):
        world.advance(5)
        world.touch("a")
    assert world.notices == [] and len(world.timers) == 1
    assert world.sent < 10
    world.advance(12.1)
    assert world.notices == ["a"]


def test_two_agents_share_one_timer_and_expire_separately(world):
    world.touch("a")
    world.advance(3)
    world.touch("b")
    assert len(world.timers) == 1
    world.advance(9.1)
    assert world.notices == ["a"] and len(world.timers) == 1
    world.advance(3)
    assert world.notices == ["a", "b"] and world.timers == {}


def test_an_earlier_new_deadline_rearms_at_once(world):
    world.rows(a=1_800_000)
    world.touch("b")
    assert [round(at - world.now, 2) for at, _ in world.timers.values()] == [12.0]
    world.rows(c=2_000)
    assert [round(at - world.now, 2) for at, _ in world.timers.values()] == [2.0]
    world.advance(2.1)
    assert world.notices == ["c"]


def test_a_reread_replaces_a_row_deadline_and_close_disarms(world):
    world.rows(a=2_000)
    world.rows(a=None)
    world.advance(5)
    assert world.notices == [] and world.timers == {}
    world.touch("a")
    world.deadline.close()
    assert world.timers == {}
    world.touch("b")
    assert world.timers == {}


def test_a_restarted_actor_asks_for_a_full_reread_and_arms_again(world):
    world.touch("a")
    world.timers.clear()
    world.deadline.restarted()
    assert world.notices == [None]
    world.rows()
    assert len(world.timers) == 1


@pytest.mark.parametrize(("facts", "before", "after"), [
    (dict(open_count=1, since_monotonic_ms=0), "in-turn", "suspected-stuck"),
])
def test_the_reported_transition_is_exactly_where_the_run_state_changes(facts, before, after):
    policy = RunPolicy(turn_long_after_ms=9_000)
    facts = RunFacts(known=True, running=True, **facts)
    due = next_transition_ms(facts, policy, monotonic_ms=100) + 100
    state = lambda at: derive_run_state(facts, policy, now_ms=at, monotonic_ms=at)["state"]  # noqa: E731
    assert state(due - 1) == before
    assert state(due) == after
    assert next_transition_ms(facts, policy, monotonic_ms=due) is None


def test_a_permission_wait_reports_its_long_wait_threshold():
    facts = RunFacts(known=True, running=True, open_count=1, permission_supported=True, waits=(("p", 1_000),))
    policy = RunPolicy(turn_long_after_ms=None, permission_long_after_ms=300_000)
    assert next_transition_ms(facts, policy, monotonic_ms=1_000) == 300_000
    row = lambda at: derive_run_state(facts, policy, now_ms=at, monotonic_ms=at)["suspicions"]  # noqa: E731
    assert row(300_999) == [] and row(301_000) == ["permission-wait-long"]


def test_twenty_polled_workers_for_a_minute_report_nothing_and_share_the_wakes(world):
    """Recorded in the PR: 0 notices (so 0 rereads and 0 frames) and the number of timer wakes."""
    names = [f"w{index}" for index in range(20)]
    for index, name in enumerate(names):
        world.polled[name] = world.now + index * 0.025
    world.rows(contacts=names)
    armed = world.sent
    for _ in range(120):
        world.advance(0.5)
        for index, name in enumerate(names):
            world.polled[name] = world.now + index * 0.025
    print("COUNT workers=20 seconds=60 notices", len(world.notices), "wakes", world.sent - armed)
    assert world.notices == [] and len(world.timers) == 1
    assert world.sent - armed <= 15


def test_only_the_worker_whose_contact_really_lapsed_is_reported_once(world):
    world.polled.update(a=world.now, b=world.now)
    world.rows(contacts=("a", "b"))
    for _ in range(12):
        world.advance(1)
        world.polled["b"] = world.now
    assert world.notices == ["a"]


def test_without_demand_nothing_is_armed_and_a_new_demand_starts_clean(world):
    world.touch("a")
    world.deadline.demand(False)
    assert world.timers == {}
    world.touch("b")
    world.rows(c=1_000)
    world.advance(60)
    assert world.timers == {} and world.notices == []
    world.deadline.demand(True)
    world.liveness.touch("a")
    world.rows(full=True)
    assert len(world.timers) == 1
    world.advance(12.1)
    assert world.notices == ["a"]


def test_a_heartbeat_expiring_while_a_full_report_travels_is_still_reported(world):
    world.touch("a")
    world.advance(12.003)
    world.rows(full=True)
    world.advance(60)
    assert world.notices == ["a"]
