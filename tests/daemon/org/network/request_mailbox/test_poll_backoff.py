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
