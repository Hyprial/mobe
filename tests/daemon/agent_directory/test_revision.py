"""The agent directory revision owner (#1543, design §A.3).

The owner keeps one normalized digest per agent row, bumps its revision only when
a digest changes, and calls the hub once per bump.  Notices only mark it dirty;
one worker recomputes only the reported agents (all of them for a notice without
an actor), with at most one recompute pending behind a running one.
"""

import threading

import pytest

from mobe.core.app.composition.agent_directory import AgentDirectoryRevision, normalized_agent_row

ROW = {
    "actor": "a", "uri": "agent:a", "status": "dormant (idle 5m; auto-restore threshold 1h)",
    "heartbeatAgeSeconds": 1.5, "idleAgeMs": 300_000, "blockedAgeMs": None,
    "runState": {"state": "idle", "revision": 4, "observedAtMs": 10, "turnAgeMs": 7},
    "activityHints": {"agentHomeMtimeMs": 1, "hasSession": True},
}


class Rows:
    def __init__(self):
        self.rows = {"a": dict(ROW)}
        self.reads = 0
        self.asked = []
        self.gate = None
        self.fail = 0

    def __call__(self, actors):
        self.reads += 1
        self.asked.append(actors)
        if self.gate is not None:
            self.gate.wait(5)
        if self.fail:
            self.fail -= 1
            raise OSError("supervisor unavailable")
        keys = self.rows if actors is None else actors
        return {key: None if key not in self.rows else dict(self.rows[key]) for key in keys}


class Hub:
    """The hub's side of the owner: whether anyone wants agents frames, and one call per bump."""

    def __init__(self, wanted=True):
        self.wanted, self.bumps, self.agents_demand = wanted, [], None

    def agents_wanted(self):
        return self.wanted

    def agents_changed(self):
        self.bumps.append(1)

    def want(self, wanted):
        self.wanted = wanted
        self.agents_demand()


@pytest.fixture
def owner():
    rows, hub = Rows(), Hub(wanted=False)
    revision, bumps = AgentDirectoryRevision(rows, hub), hub.bumps
    revision.start()
    hub.want(True)
    try:
        yield revision, rows, bumps
    finally:
        revision.close()


def test_normalization_drops_read_time_fields_and_keeps_the_status_category():
    normal = normalized_agent_row(ROW)
    assert normal["status"] == "dormant"
    assert not {"heartbeatAgeSeconds", "idleAgeMs", "blockedAgeMs"} & set(normal)
    assert normal["runState"] == {"state": "idle"}
    assert normal["activityHints"] == {"hasSession": True}


def test_start_seeds_the_baseline_and_an_unchanged_or_time_only_notice_never_bumps(owner):
    revision, rows, bumps = owner
    revision.notice("a")
    assert revision.flush()
    rows.rows["a"].update(heartbeatAgeSeconds=9.0, idleAgeMs=1, status="dormant (idle 9m; auto-restore threshold 1h)")
    rows.rows["a"]["runState"] = {**ROW["runState"], "revision": 9, "observedAtMs": 99}
    revision.notice("a")
    assert revision.flush()
    assert (bumps, revision.revision) == ([], 0)


def test_a_changed_row_bumps_once_and_a_removed_agent_counts(owner):
    revision, rows, bumps = owner
    rows.rows["a"]["model"] = "other"
    revision.notice("a")
    assert revision.flush()
    assert (len(bumps), revision.revision) == (1, 1)
    del rows.rows["a"]
    revision.notice(None)
    assert revision.flush()
    assert (len(bumps), revision.revision) == (2, 2)


def test_a_storm_leaves_at_most_one_recompute_pending(owner):
    revision, rows, bumps = owner
    rows.gate = threading.Event()
    before = rows.reads
    revision.notice("a")
    assert not revision.flush(0.2)
    for _ in range(100):
        revision.notice("a")
    rows.rows["a"]["model"] = "other"
    rows.gate.set()
    assert revision.flush()
    assert rows.reads - before == 2
    assert len(bumps) == 1


def test_nested_batches_bump_once_at_the_outermost_close_even_on_failure(owner):
    revision, rows, bumps = owner
    before = rows.reads
    with pytest.raises(RuntimeError):
        with revision.batch():
            rows.rows["a"]["model"] = "one"
            revision.notice("a")
            with revision.batch():
                rows.rows["a"]["cwd"] = "/two"
                revision.notice("a")
            assert revision.flush()
            assert rows.reads == before
            raise RuntimeError("reset failed midway")
    assert revision.flush()
    assert (rows.reads - before, len(bumps)) == (1, 1)


def test_a_batch_without_notices_reads_nothing(owner):
    revision, rows, bumps = owner
    before = rows.reads
    with revision.batch():
        pass
    assert revision.flush()
    assert (rows.reads, bumps) == (before, [])


def test_close_stops_the_worker_and_later_notices_are_inert():
    rows, hub = Rows(), Hub()
    revision, bumps = AgentDirectoryRevision(rows, hub), hub.bumps
    revision.start()
    assert revision.close()
    bumps.clear()
    rows.rows["a"]["model"] = "other"
    before = rows.reads
    revision.notice("a")
    assert rows.reads == before and bumps == []
    assert not any(thread.name == "agent-directory-revision" for thread in threading.enumerate())


def test_a_notice_rereads_only_its_agent_and_a_bare_notice_rereads_all(owner):
    revision, rows, bumps = owner
    rows.rows["b"] = {**ROW, "actor": "b"}
    revision.notice("b")
    assert revision.flush()
    assert rows.asked[-1] == frozenset({"b"}) and len(bumps) == 1
    revision.notice()
    assert revision.flush()
    assert rows.asked[-1] is None and len(bumps) == 1
    del rows.rows["b"]
    revision.notice("b")
    assert revision.flush()
    assert len(bumps) == 2


def test_a_failed_read_is_retried_without_a_new_notice(owner):
    revision, rows, bumps = owner
    rows.fail = 1
    rows.rows["a"]["model"] = "other"
    revision.notice("a")
    assert revision.flush(5)
    assert rows.asked[-2:] == [frozenset({"a"}), frozenset({"a"})]
    assert len(bumps) == 1
