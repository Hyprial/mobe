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


def _drive(monkeypatch, poll, *, cycles, spaces=("hidden-space",)):
    clock = SimpleNamespace(now=0.0)
    clock.monotonic = lambda: clock.now
    events = []
    worker = worker_module.OrgRequestMailboxWorker(
        poll_org=lambda space: poll(space, clock, worker),
        logger=lambda level, component, event, **fields: events.append((event, fields)),
    )
    for space in spaces:
        worker.resume_org(space)

    def wait(timeout):
        nonlocal cycles
        clock.now += timeout
        cycles -= 1
        if not cycles:
            worker.stop_event.set()

    monkeypatch.setattr(worker_module, "time", clock)
    monkeypatch.setattr(worker._wake_event, "wait", wait)
    worker._loop()
    assert "hidden" not in str(events)
    return [(name.rsplit(".", 1)[-1], fields) for name, fields in events]


def test_failure_reports_safe_fields_once_then_real_recovery(monkeypatch):
    from mobe.identity import OrgRegistryUnavailable

    def poll(space, clock, worker):
        if space == "other":
            return True
        if not clock.now:
            clock.now += 1.125
            raise OrgRegistryUnavailable("timeout").at("token")
        if clock.now < 12:
            return None
        return True

    events = _drive(monkeypatch, poll, cycles=7, spaces=("hidden-space", "other"))
    assert [name for name, _ in events] == [
        "worker_poll_failed", "worker_poll_skipped", "worker_poll_recovered"
    ]
    failed, skipped, recovered = [fields for _, fields in events]
    assert failed["code"] == "ORG_REGISTRY_UNAVAILABLE"
    assert (failed["step"], failed["reason"], failed["elapsedMs"]) == ("token", "timeout", 1125)
    assert skipped["outcome"] == "no-target"
    assert recovered["outcome"] == "executed"
    assert failed["incident"] == skipped["incident"] == recovered["incident"]


def test_poll_never_logs_arbitrary_exception_fields(monkeypatch):
    from mobe.core.domain.cells.kinds.user.interface import MailboxNotLoggedIn

    errors = iter([ValueError("hidden"), MailboxNotLoggedIn("hidden").at("hidden")])

    def poll(space, clock, worker):
        raise next(errors)

    events = _drive(monkeypatch, poll, cycles=2)
    assert [fields["code"] for _, fields in events] == ["UNEXPECTED", "NOT_LOGGED_IN"]
    assert all(fields["step"] == "worker" and fields["reason"] == "unknown" for _, fields in events)


def test_backoff_without_a_target_does_not_manufacture_a_failure(monkeypatch):
    events = _drive(monkeypatch, lambda *args: False, cycles=3)
    assert events == []


def test_registry_recovery_only_after_due_lookup(monkeypatch):
    from mobe.core.domain.cells.kinds.org.network import binding
    from mobe.core.domain.cells.kinds.org.network.authorities import sync
    from mobe.identity import OrgRegistryUnavailable

    root = "12345678-1234-4234-8234-123456789abc"
    calls = []
    monkeypatch.setattr(binding, "resolve_org_acl_space", lambda *_: (SimpleNamespace(space_id=root), None))
    monkeypatch.setattr(sync, "read_policy", lambda *_: (SimpleNamespace(policy=sync.AUTO), None))

    def lookup(org_id, *, timeout):
        assert org_id == root and timeout == 5
        calls.append(sync.time.monotonic())
        if len(calls) == 1:
            raise OrgRegistryUnavailable("timeout").at("token")
        return None

    port = SimpleNamespace(get_join_address=lookup)
    admission = SimpleNamespace(registry_lifecycle=True, org_registry_claim=lambda: port)
    app = SimpleNamespace(org_request_admission=admission)

    def poll(space, clock, worker):
        monkeypatch.setattr(sync, "time", clock)
        worker.polls.query("mailbox", lambda: ())
        if clock.now == 15:
            return None
        sync.offer_to_new_device(app, root, None, polls=worker.polls)
        return True

    events = _drive(monkeypatch, poll, cycles=26, spaces=(root,))
    assert calls == [0, 60, 120]
    assert [fields.get("outcome", "failed") for _, fields in events] == [
        "failed", "not-due", "no-target", "not-due", "executed",
    ]
    assert {fields["operation"] for _, fields in events} == {"registry"}
    assert [fields.get("reloginRequired") for _, fields in events[:1]] == [False]
    assert events[-1][0] == "worker_poll_recovered"


def test_mailbox_and_registry_report_independent_timing_and_recovery(monkeypatch):
    from mobe.identity import MailboxUnavailable, OrgRegistryNotLoggedIn

    def poll(space, clock, worker):
        def mailbox():
            clock.now += 2
            if clock.now == 2:
                raise MailboxUnavailable("network-unreachable").at("mailbox")

        def registry():
            clock.now += 3
            if clock.now == 5:
                raise OrgRegistryNotLoggedIn("relogin-required").at("token")

        try:
            worker.polls.query("mailbox", mailbox)
        except MailboxUnavailable:
            pass
        if 5 < clock.now < 25:
            worker.polls.not_due()
        else:
            worker.polls.query("registry", registry)
        return True

    events = _drive(monkeypatch, poll, cycles=6)
    failures = [fields for name, fields in events if name == "worker_poll_failed"]
    assert [(e["operation"], e["elapsedMs"], e["reloginRequired"]) for e in failures] == [
        ("mailbox", 2000, False), ("registry", 3000, True),
    ]
    assert failures[0]["incident"] != failures[1]["incident"]
    recovered = [fields for name, fields in events if name == "worker_poll_recovered"]
    assert [e["incident"] for e in recovered] == [e["incident"] for e in failures]
    assert [e["elapsedMs"] for e in recovered] == [2000, 3000]


def test_durable_poll_events_omit_identifiers_and_do_not_recover_across_logins(tmp_path, monkeypatch):
    import json

    from mobe.identity import OrgRegistryUnavailable
    from mobe.kernel import Logger

    logger = Logger.daemon(tmp_path, name="test")
    now = 0
    generation = 1

    def poll(space):
        if generation == 1:
            raise OrgRegistryUnavailable("timeout").at("token")
        return True

    worker = worker_module.OrgRequestMailboxWorker(
        poll_org=poll,
        logger=lambda level, component, event, **fields: logger.bind(component=component).log(level, event, **fields),
        account_generation=lambda: generation,
        can_recover_generation=lambda old, new: (old, new) == (1, 2),
    )
    worker._expected_generation = generation
    worker.resume_org("hidden-account-space")

    def wait(timeout):
        nonlocal now, generation
        now += timeout
        generation = 2
        if now > 15:
            worker.stop_event.set()

    monkeypatch.setattr(worker_module, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(worker._wake_event, "wait", wait)
    worker._loop()
    raw = logger.path.read_text(encoding="utf-8")
    assert "hidden" not in raw
    rows = [json.loads(line) for line in raw.splitlines()]
    assert [row["event"] for row in rows] == [
        "org.request.worker_poll_failed",
        "org.request.worker_cancelled_generation_change",
        "org.request.worker_recovered_generation_change",
    ]
    failure = rows[0]
    assert (failure["step"], failure["reason"], failure["code"]) == ("token", "timeout", "ORG_REGISTRY_UNAVAILABLE")
    assert not failure["reloginRequired"]


def test_mailbox_failure_cannot_mask_later_worker_failure(monkeypatch):
    from mobe.identity import MailboxUnavailable

    def poll(space, clock, worker):
        def unavailable():
            raise MailboxUnavailable("server-error").at("mailbox")

        try:
            worker.polls.query("mailbox", unavailable)
        except MailboxUnavailable:
            pass
        raise TimeoutError("hidden detail")

    events = _drive(monkeypatch, poll, cycles=1)
    assert [(fields["operation"], fields["code"]) for _, fields in events] == [
        ("mailbox", "MAILBOX_UNAVAILABLE"), ("worker", "TIMEOUT")
    ]


def test_a_login_that_ended_is_reported_once_per_reason_until_it_works_again(monkeypatch):
    from mobe.identity import OrgRegistryNotLoggedIn, OrgRegistryUnavailable

    calls = []

    def poll(space, clock, worker):
        if len(calls) % 2:
            calls.append("not-due")
            worker.polls.not_due()
            return True
        calls.append("asked")

        def lookup():
            if len(calls) < 6:
                raise OrgRegistryNotLoggedIn("no-credential").at("token")
            if len(calls) < 12:
                raise OrgRegistryNotLoggedIn("relogin-required").at("token")
            if len(calls) < 14:
                raise OrgRegistryUnavailable("timeout").at("token")

        worker.polls.query("registry", lookup)
        return True

    events = _drive(monkeypatch, poll, cycles=60)
    assert calls.count("asked") > 7
    assert [(name, fields.get("reason"), fields.get("reloginRequired")) for name, fields in events if name != "worker_poll_skipped"] == [
        ("worker_poll_failed", "no-credential", True),
        ("worker_poll_failed", "relogin-required", True),
        ("worker_poll_failed", "timeout", False),
        ("worker_poll_recovered", None, None),
    ]
    assert [fields.get("reason") for _, fields in events[:3]] == ["no-credential", "relogin-required", "timeout"]
    assert len({fields["incident"] for _, fields in events}) == 1


def test_the_same_refusal_with_a_new_text_each_time_is_reported_once(monkeypatch):
    from mobe.identity import OrgRegistryNotLoggedIn

    calls = []

    def poll(space, clock, worker):
        calls.append(space)

        def lookup():
            raise OrgRegistryNotLoggedIn(f"request {len(calls)} refused at {clock.now}").at(f"step-{len(calls)}")

        worker.polls.query("registry", lookup)
        return True

    events = _drive(monkeypatch, poll, cycles=60)
    assert len(calls) > 3
    assert [(name, fields["code"], fields["step"], fields["reason"]) for name, fields in events] == [
        ("worker_poll_failed", "NOT_LOGGED_IN", "worker", "unknown")
    ]
