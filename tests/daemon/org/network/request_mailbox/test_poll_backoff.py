"""Per-mailbox retry timing for authority list failures."""

from types import SimpleNamespace

from mobe.core.domain.cells.kinds.org.network.request import worker as worker_module


def test_list_failure_backs_off_one_mailbox_and_success_restores_cadence(monkeypatch):
    now = 0
    calls = {"healthy": [], "recovering": []}

    def poll(space):
        calls[space].append(now)
        return space == "healthy" or len(calls[space]) >= 4

    worker = worker_module.OrgRequestMailboxWorker(poll_org=poll)
    for space in calls:
        worker.resume_org(space)

    def wake(timeout):
        nonlocal now
        now += 1
        if now > 35:
            worker.stop_event.set()

    monkeypatch.setattr(worker_module, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(worker._wake_event, "wait", wake)
    worker._loop()
    assert calls["recovering"] == [0, 5, 15, 30, 35]
    assert calls["healthy"] == list(range(0, 36, 5))

def _observe_polls(monkeypatch, costs, *, until, failures=None):
    now = 0.0
    calls = {space: [] for space in costs}
    waits = []

    def poll(space):
        nonlocal now
        calls[space].append(now)
        now += costs[space]
        return len(calls[space]) > (failures or {}).get(space, 0)

    worker = worker_module.OrgRequestMailboxWorker(poll_org=poll)
    for space in costs:
        worker.resume_org(space)

    def wait(timeout):
        nonlocal now
        assert 0 <= timeout <= 5
        waits.append(timeout)
        assert len(waits) < 40
        now += timeout
        if now > until:
            worker.stop_event.set()

    monkeypatch.setattr(worker_module, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(worker._wake_event, "wait", wait)
    worker._loop()
    return calls, waits


def test_slow_mailboxes_keep_independent_deadlines_after_each_read(monkeypatch):
    calls, _ = _observe_polls(monkeypatch, {"first": 2, "second": 3}, until=21)
    assert calls == {"first": [0, 7, 14, 21], "second": [2, 10, 18]}


def test_overdue_mailbox_resumes_as_soon_as_busy_worker_is_free(monkeypatch):
    calls, waits = _observe_polls(monkeypatch, {"first": 1, "second": 7}, until=9)
    assert waits[0] == 0
    assert calls == {"first": [0, 8], "second": [1]}


def test_interleaved_failure_keeps_backoff_without_delaying_other_mailboxes(monkeypatch):
    calls, _ = _observe_polls(monkeypatch, {"a": 1, "b": 2}, until=25, failures={"a": 2})
    assert calls == {"a": [0, 6, 17, 24], "b": [1, 8, 15, 22]}


def test_idle_worker_keeps_generation_checks_bounded(monkeypatch):
    calls, waits = _observe_polls(monkeypatch, {}, until=10)
    assert calls == {}
    assert waits == [5, 5, 5]
