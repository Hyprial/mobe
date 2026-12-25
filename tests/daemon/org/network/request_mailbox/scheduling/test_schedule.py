"""Run the daemon's periodic queries against a fake clock and mailbox service."""

from dataclasses import replace
from itertools import pairwise
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.org.network.authorities import login, sync
from mobe.core.domain.cells.kinds.org.network.create import sub_org
from mobe.core.domain.cells.kinds.org.network.request import worker as worker_module
from mobe.core.domain.cells.kinds.org.network.request.address import OrgAddressV2
from mobe.core.domain.cells.kinds.org.network.request.invitations.polling import PollTarget
from mobe.core.domain.cells.kinds.org.network.request.ports import MailboxRequestItem, MailboxRequestPage
from mobe.core.domain.cells.kinds.org.network.request.scheduling import MailboxKey, MailboxSchedule, MailboxWork
from mobe.core.domain.cells.kinds.org.network.request.scheduling import targets as scheduling_targets
from mobe.core.domain.cells.kinds.user.interface import MailboxRateLimited


ISSUER = "https://issuer.example.test"
EPOCH = 1_800_000_000


class MailboxService:
    def __init__(self, clock, allowance, quiet):
        self.clock = clock
        self.allowance = allowance
        self.quiet = quiet
        self.calls = []
        self.refusals = []
        self.last_accepted = None
        self.accepted = 0
        self.next_refusal: int | None = None

    def list_requests(self, box, **_):
        now = self.clock.now
        self.calls.append((now, box))
        if self.last_accepted is None or now - self.last_accepted >= self.quiet:
            self.accepted = 0
        if self.next_refusal is not None or self.accepted >= self.allowance:
            delay = self.next_refusal or self.quiet * 1000
            self.next_refusal = None
            self.refusals.append((now, box, delay))
            raise MailboxRateLimited(retry_after_ms=None if delay == -1 else delay)
        self.accepted += 1
        self.last_accepted = now
        return MailboxRequestPage(())


class Daemon:
    def __init__(self, monkeypatch, tmp_path, ages, *, public=False, allowance=250, quiet=50):
        self.clock = SimpleNamespace(now=0.0)
        self.clock.monotonic = lambda: self.clock.now
        self.clock.time = lambda: self.clock.now + EPOCH
        self.service = MailboxService(self.clock, allowance, quiet)
        self.ages = dict(enumerate(ages))
        self.public = public
        self.generation: tuple[str, str, str, int] = ("owner", "uid", ISSUER, 1)
        self.spaces = [SimpleNamespace(space_id=str(i), name=f"group-{i}", owner="owner") for i in self.ages]
        self.app = SimpleNamespace(
            owner="owner", node_id="node", mobe_home=tmp_path,
            network_isolated=False, _orgfs_runtime=SimpleNamespace(facade=SimpleNamespace(spaces=lambda: self.spaces)),
            _request_mailbox_ports=SimpleNamespace(
                mailbox=self.service, deployed_issuer=lambda: ISSUER, account_generation=lambda: self.generation,
            ),
            _log=lambda *_args, **_kwargs: None,
        )
        monkeypatch.setattr(worker_module, "time", self.clock)
        monkeypatch.setattr(sync, "time", self.clock)
        monkeypatch.setattr(sub_org, "effective_tailnet_id", lambda _fs, _home, _org, *, space_id: space_id)
        monkeypatch.setattr(worker_module, "_is_live_tailnet_authority", lambda *_: True)
        monkeypatch.setattr(worker_module, "mailbox_upkeep", lambda *_args, **_kwargs: lambda: None)
        monkeypatch.setattr(worker_module, "poll_targets", self.targets)
        monkeypatch.setattr(scheduling_targets, "poll_targets", self.targets)
        monkeypatch.setattr(scheduling_targets, "invitation_box", self.invitation_box)
        monkeypatch.setattr(worker_module.OrgRequestMailboxWorker, "start", lambda _: None)
        self.monkeypatch = monkeypatch
        self.worker = self.start()

    def start(self):
        worker = worker_module.start_org_request_mailbox_worker_for_app(self.app)
        assert worker is not None
        worker._expected_generation = self.generation
        return worker

    def targets(self, _home, _fs, space, _now, _ports=None):
        targets = [PollTarget(ISSUER, f"p-{space}", None, False)] if self.public else []
        if self.ages[int(space)] is not None:
            targets.append(PollTarget(ISSUER, f"i-{space}", None, True))
        return targets

    def invitation_box(self, _home, space):
        age = self.ages[int(space)]
        if age is None:
            return None
        expiry = (EPOCH + 3600 - age) * 1000
        return SimpleNamespace(grants={"sample": [expiry, None]})

    def run(self, until, *, actions=None):
        actions = dict(actions or {})

        def wait(timeout):
            deadline = self.clock.now + timeout
            if actions and min(actions) <= deadline:
                self.clock.now = min(actions)
                actions.pop(self.clock.now)()
            else:
                self.clock.now = deadline
            if self.clock.now >= until:
                self.worker.stop_event.set()

        self.monkeypatch.setattr(self.worker._wake_event, "wait", wait)
        self.monkeypatch.setattr(self.worker, "is_running", lambda: True)
        self.worker._loop()
        return self.service.calls


def timings(calls, box):
    return [time for time, queried in calls if queried == box]


def assert_gap(calls):
    assert all(after - before >= 2.5 for (before, _), (after, _) in pairwise(calls))


@pytest.mark.parametrize("count", [1, 2, 5])
@pytest.mark.parametrize("age,duration", [(0, 600), (1200, 7200)])
def test_measured_cadence_and_fair_turns(monkeypatch, tmp_path, count, age, duration):
    daemon = Daemon(monkeypatch, tmp_path, [age] * count)
    if age:
        scheduled_mailboxes = worker_module.scheduled_mailboxes

        def sustained_older_state(*args):
            return [replace(work, expires_at=float("inf")) for work in scheduled_mailboxes(*args)]

        monkeypatch.setattr(worker_module, "scheduled_mailboxes", sustained_older_state)
    calls = daemon.run(duration)
    per_box = [timings(calls, f"i-{i}") for i in range(count)]
    pauses = []
    for refused_at, _, _ in daemon.service.refusals:
        next_query = next((when for when, _ in calls if when > refused_at), None)
        if next_query is not None:
            pauses.append(next_query - refused_at)
    print(f"age={age} duration={duration} orgs={count} queries={[len(t) for t in per_box]} "
          f"refusals={len(daemon.service.refusals)} observed_pauses={pauses}")
    assert_gap(calls)
    assert max(map(len, per_box)) - min(map(len, per_box)) <= 1
    interval = 20 if age else max(5, 2.5 * count)
    assert all(all(after - before == interval for before, after in pairwise(times[:10])) for times in per_box)
    if not age:
        assert daemon.service.refusals == []
    else:
        assert pauses and set(pauses) == {65}


def test_idle_organizations_do_not_query(monkeypatch, tmp_path):
    daemon = Daemon(monkeypatch, tmp_path, [None] * 5)
    scans = []
    scheduled_mailboxes = worker_module.scheduled_mailboxes

    def observe(app, space, now_ms, now):
        scans.append((now, space))
        return scheduled_mailboxes(app, space, now_ms, now)

    monkeypatch.setattr(worker_module, "scheduled_mailboxes", observe)
    assert daemon.run(10_800) == []
    assert daemon.service.refusals == []
    assert [now for now, space in scans if space == "0"] == list(range(0, 10_800, 75))


@pytest.mark.parametrize("delay,wait", [(80_000, 80), (1000, 65), (-1, 65)])
def test_refusal_pauses_all_organizations_and_both_mailboxes(monkeypatch, tmp_path, delay, wait):
    daemon = Daemon(monkeypatch, tmp_path, [0, 0], public=True)
    daemon.service.next_refusal = delay
    calls = daemon.run(wait + 20)
    assert calls[0][0] == 0
    assert calls[1][0] == wait
    assert {box for _, box in calls[1:]} == {"i-0", "i-1", "p-0", "p-1"}
    assert_gap(calls)


@pytest.mark.parametrize("ages", [[0] * 5, [1200, 1200, 1200, 0, 0]])
def test_recent_invitation_mailboxes_go_first_after_pause(monkeypatch, tmp_path, ages):
    daemon = Daemon(monkeypatch, tmp_path, ages, public=True)
    daemon.service.next_refusal = 1000
    invited = {f"i-{i}" for i in range(len(ages))}
    fresh = {f"i-{i}" for i, age in enumerate(ages) if not age}
    request_at = 0.001
    requests = {}
    observed = {}
    list_requests = daemon.service.list_requests

    def submit():
        for box in invited:
            requests[box] = MailboxRequestItem(box, f"request-{box}", "pending", created_at_ms=EPOCH * 1000 + 1)

    def read(box, **kwargs):
        page = list_requests(box, **kwargs)
        return MailboxRequestPage((requests.pop(box),)) if box in requests else page

    def process(*, item, **_):
        observed[item.mailbox_id] = daemon.clock.now
        return "approved"

    monkeypatch.setattr(daemon.service, "list_requests", read)
    monkeypatch.setattr(worker_module, "_process_one_item", process)
    calls = daemon.run(115, actions={request_at: submit})
    recovered = calls[1:1 + len(fresh)]
    assert {box for _, box in recovered} == fresh
    assert observed.keys() == invited
    fresh_worst = max(observed[box] for box in fresh) - request_at
    worst = max(observed.values()) - request_at
    print(f"fresh={len(fresh)} recovery_order={recovered} fresh_worst={fresh_worst:g}s worst={worst:g}s")
    assert fresh_worst == pytest.approx(65 + 2.5 * (len(fresh) - 1) - request_at)
    assert worst < 120


@pytest.mark.parametrize("paused", [False, True])
def test_invitation_is_due_immediately_but_respects_pause(monkeypatch, tmp_path, paused):
    daemon = Daemon(monkeypatch, tmp_path, [1200], public=False)
    if paused:
        daemon.service.next_refusal = 1000

    def issue():
        from mobe.core.app.application import DaemonApplication

        DaemonApplication._on_org_invitation_issued(daemon.app, "group-0", "0", "i-0", (EPOCH + 3) * 1000)

    calls = daemon.run(75, actions={3: issue})
    assert timings(calls, "i-0")[:3] == ([0, 65, 70] if paused else [0, 3, 8])


@pytest.mark.parametrize("stop", [True, False])
def test_pause_can_end_with_stop_or_account_change(monkeypatch, tmp_path, stop):
    daemon = Daemon(monkeypatch, tmp_path, [0, 0])
    daemon.service.next_refusal = 200_000

    def cancel():
        if stop:
            daemon.worker.stop()
        else:
            daemon.generation = ("other", "other", ISSUER, 2)

    calls = daemon.run(210, actions={5: cancel})
    assert [when for when, _ in calls] == [0]
    assert daemon.clock.now == 5
    assert daemon.worker.stop_event.is_set()


@pytest.mark.parametrize("known_start", [False, True])
def test_device_sync_refusal_uses_the_same_pause(monkeypatch, tmp_path, known_start):
    daemon = Daemon(monkeypatch, tmp_path, [None, 0])
    principal = object()
    daemon.app._org_waiting_authorities = {"0": login.WaitingAuthority(
        "group-0", OrgAddressV2("0", ISSUER, "sync-0", "unused"), principal,
        started_at_ms=EPOCH * 1000 if known_start else None,
    )}
    row = SimpleNamespace(role="authority", closed=False, replica_peer=None)
    service = SimpleNamespace(_bind_scope=lambda target: target, _tailnet_status=lambda _: SimpleNamespace(tailnet=lambda _: row))
    daemon.app.org_request_admission = SimpleNamespace(principal=lambda: principal, authority_service=lambda: service)
    monkeypatch.setattr(sync, "has_replica", lambda *_: False)
    daemon.worker = daemon.start()
    daemon.service.next_refusal = 70_000
    calls = daemon.run(100)
    assert calls[:2] == [(0, "sync-0"), (70, "i-1")]
    interval = 5 if known_start else 20
    assert timings(calls, "sync-0")[:3] == [0, 72.5, 72.5 + interval]


def test_two_daemon_schedules_recover_with_one_service(monkeypatch, tmp_path):
    daemon = Daemon(monkeypatch, tmp_path, [])
    daemon.service = MailboxService(daemon.clock, 2, 50)
    schedules = [MailboxSchedule(daemon.clock.monotonic, fast=5, gap=2.5) for _ in range(2)]
    for index, schedule in enumerate(schedules):
        schedule.update([MailboxWork(MailboxKey(str(index), f"box-{index}", "mailbox"))])

    while daemon.clock.now < 100:
        for schedule in schedules:
            key = schedule.ready(set())
            if key is None:
                continue
            try:
                daemon.service.list_requests(key.mailbox_id)
            except MailboxRateLimited as error:
                schedule.complete(key, False, queried_at=daemon.clock.now,
                                  refusal=(daemon.clock.now, error.retry_after_ms))
            else:
                schedule.complete(key, True, queried_at=daemon.clock.now)
        daemon.clock.now += min(schedule.delay() for schedule in schedules)

    assert daemon.service.calls == [
        (0, "box-0"), (0, "box-1"), (20, "box-0"), (20, "box-1"), (85, "box-0"), (85, "box-1"),
    ]
    assert [(when, box) for when, box, _ in daemon.service.refusals] == [(20, "box-0"), (20, "box-1")]


def test_a_new_request_speeds_up_its_mailbox_until_it_ages(monkeypatch, tmp_path):
    daemon = Daemon(monkeypatch, tmp_path, [None], public=True)
    list_requests = daemon.service.list_requests
    item = MailboxRequestItem("p-0", "request", "pending", created_at_ms=(EPOCH + 18) * 1000)

    def read(box, **kwargs):
        page = list_requests(box, **kwargs)
        return MailboxRequestPage((item,)) if daemon.clock.now >= 18 else page

    monkeypatch.setattr(daemon.service, "list_requests", read)
    monkeypatch.setattr(worker_module, "_process_one_item", lambda **_: "deferred")
    calls = daemon.run(650)
    assert timings(calls, "p-0")[:5] == [0, 20, 25, 30, 35]
    assert timings(calls, "p-0")[-4:] == [605, 610, 615, 635]


def test_expired_invitation_is_no_longer_queried(monkeypatch, tmp_path):
    daemon = Daemon(monkeypatch, tmp_path, [3570])
    calls = daemon.run(150)
    assert timings(calls, "i-0") == [0, 20]


def test_manual_probe_does_not_set_or_end_the_periodic_pause(monkeypatch, tmp_path):
    from mobe.core.domain.cells.kinds.org.network.request.policy import _mailbox_is_open

    daemon = Daemon(monkeypatch, tmp_path, [0])
    daemon.service.next_refusal = 1000
    ports = daemon.app._request_mailbox_ports

    def successful_probe():
        assert _mailbox_is_open(ports, "i-0")

    def refused_probe():
        daemon.service.next_refusal = 120_000
        with pytest.raises(MailboxRateLimited):
            _mailbox_is_open(ports, "i-0")

    calls = daemon.run(74, actions={5: successful_probe, 15: refused_probe})
    assert timings(calls, "i-0") == [0, 5, 15, 65, 70]


def test_repeated_invitation_wakes_leave_turns_for_other_mailboxes(monkeypatch, tmp_path):
    daemon = Daemon(monkeypatch, tmp_path, [0] * 5)

    def issue():
        daemon.worker.resume_org("0", invitation=("i-0", int(daemon.clock.time() * 1000)))

    calls = daemon.run(60, actions={second: issue for second in range(1, 60)})
    for index in range(1, 5):
        turns = timings(calls, f"i-{index}")
        assert turns[0] <= 20
        assert max(after - before for before, after in pairwise(turns)) <= 20
    assert_gap(calls)


def test_directory_scan_failure_keeps_other_turns_and_remembers_the_schedule(monkeypatch, tmp_path):
    daemon = Daemon(monkeypatch, tmp_path, [1200, 0])
    scans = []
    logs = []
    scheduled_mailboxes = worker_module.scheduled_mailboxes

    def scan(app, space, now_ms, now):
        if space == "0":
            scans.append(now)
            if now == 5:
                raise OSError("directory busy")
        return scheduled_mailboxes(app, space, now_ms, now)

    def log(_level, _area, event, **fields):
        if event.startswith("org.request.worker_poll_"):
            logs.append((daemon.clock.now, event, fields["incident"]))

    monkeypatch.setattr(worker_module, "scheduled_mailboxes", scan)
    daemon.worker.polls.log = log
    calls = daemon.run(25)
    assert scans[:3] == [0, 5, 10]
    assert timings(calls, "i-0") == [0, 20]
    assert timings(calls, "i-1") == [2.5, 7.5, 12.5, 17.5, 22.5]
    assert logs == [
        (5, "org.request.worker_poll_failed", 1),
        (10, "org.request.worker_poll_recovered", 1),
    ]


def test_directory_scan_failure_preserves_issuance_until_mailbox_is_seen(monkeypatch, tmp_path):
    daemon = Daemon(monkeypatch, tmp_path, [None, 0])
    scans = []
    logs = []
    scheduled_mailboxes = worker_module.scheduled_mailboxes

    def scan(app, space, now_ms, now):
        if space == "0":
            scans.append(now)
            if 3 <= now < 13:
                raise OSError("directory busy")
        return scheduled_mailboxes(app, space, now_ms, now)

    def issue():
        daemon.ages[0] = 1200
        daemon.worker.resume_org("0", invitation=("i-0", (EPOCH + 3) * 1000))

    def log(_level, _area, event, **fields):
        if event.startswith("org.request.worker_poll_"):
            logs.append((daemon.clock.now, event, fields["incident"]))

    monkeypatch.setattr(worker_module, "scheduled_mailboxes", scan)
    daemon.worker.polls.log = log
    calls = daemon.run(30, actions={3: issue})
    assert scans[:4] == [0, 3, 8, 13]
    turns = timings(calls, "i-0")
    assert 13 <= turns[0] <= 18
    assert 5 <= turns[1] - turns[0] <= 7.5
    assert timings(calls, "i-1")[:3] == [0, 5, 10]
    assert logs == [
        (3, "org.request.worker_poll_failed", 1),
        (13, "org.request.worker_poll_recovered", 1),
    ]


def test_registry_upkeep_runs_during_the_poll_pause(monkeypatch, tmp_path):
    daemon = Daemon(monkeypatch, tmp_path, [0])
    checks, accounts = [], []
    lifecycle = SimpleNamespace(
        reregistration=SimpleNamespace(check=lambda: checks.append(daemon.clock.now)),
        account_records=SimpleNamespace(check=lambda: accounts.append(daemon.clock.now)),
    )
    monkeypatch.setattr(worker_module, "registry_lifecycle", lambda _: lifecycle)
    daemon.service.next_refusal = 1000
    assert daemon.run(65) == [(0, "i-0")]
    assert checks == accounts == list(range(0, 65, 5))
