"""Invitation mailboxes are released when idle and never reused once the issuer closed them.

The issuer fake keeps the server's rules that matter here: ten open mailboxes,
an idempotent close, and ``mailbox_closed`` for every use of a closed mailbox.
"""

from contextlib import ExitStack
from datetime import UTC, datetime
import json
import threading
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.org.network import ipc as org_ipc
from mobe.core.domain.cells.kinds.org.network.request import (
    MailboxCapacityReached, MailboxClosed, MailboxCreated, MailboxRequestPage, OrgAddressV2,
    OrgRequestMailboxWorker, RequestMailboxPorts, process_org_mailbox_once, read_private_mailbox,
)
from mobe.core.domain.cells.kinds.org.network.request import policy, worker as worker_module
from mobe.core.domain.cells.kinds.org.network.request.invitations import (
    AccountInvitation, invitation_box, open_invitation, register_invitation,
)
from mobe.core.domain.cells.kinds.org.network.request.operations import account_invite
from mobe.core.domain.cells.kinds.org.network.request.store import mailbox_space_lock
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.core.domain.cells.kinds.user.interface import (
    MailboxCapabilityMissing,
    MailboxPrincipalMismatch,
    MailboxUnauthorized,
)
from mobe.identity import (
    MailboxClosedError,
    MailboxNotFound,
    MailboxUnavailable,
)
from mobe.core.domain.cells.kinds.user.interface import LocalMailbox
from mobe.kernel import DaemonRequestError
from tests.support.tailnet_membership import key

ISSUER = "https://auth.example.com"
NOW = 1_800_000_000_000
HOUR = 3_600_000
DAY = 24 * HOUR
PIN = key("pin")


def space(number):
    return f"00000000-0000-4000-8000-{number:012d}"


def team(number):
    return f"group-team-{number}"


class Issuer:
    def __init__(self, limit=10):
        self.limit, self.now = limit, NOW
        self.open, self.records, self.creates, self.closes, self.probes = set(), {}, [], [], []
        self.close_error = self.probe_error = self.create_error = self.before_close = None

    def create_mailbox(self, org_id, *, timeout=None):
        self.creates.append(org_id)
        if self.create_error:
            raise self.create_error
        if len(self.open) >= self.limit:
            raise MailboxCapacityReached
        name = f"mbx-{len(self.creates)}"
        self.open.add(name)
        self.records[name] = LocalMailbox(org_id, name, self.now)
        return MailboxCreated(name, ISSUER, self.now)

    def lookup_mailbox_for_org(self, org_id):
        rows = [r for r in self.records.values() if r.org_id == org_id]
        return MailboxCreated(rows[-1].mailbox_id, ISSUER, rows[-1].created_at_ms) if rows else None

    def local_mailboxes(self):
        return tuple(self.records.values())

    def list_requests(self, mailbox_id, *, cursor=None, limit=None, timeout=None):
        self.probes.append(mailbox_id)
        if self.probe_error:
            raise self.probe_error
        if mailbox_id not in self.open:
            raise MailboxClosedError("mailbox-closed", status_code=410, remote_error="mailbox_closed")
        return MailboxRequestPage(items=(), next_cursor=None)

    def close_mailbox(self, mailbox_id, *, timeout=None):
        self.closes.append(mailbox_id)
        if self.before_close:
            self.before_close()
        if self.close_error:
            raise self.close_error
        self.open.discard(mailbox_id)
        self.records.pop(mailbox_id, None)
        return MailboxClosed(mailbox_id, True)

    def forget_mailbox_capability(self, mailbox_id):
        return self.records.pop(mailbox_id, None) is not None


class Authority:
    """One authority device; membership and directory checks are not under test."""

    def __init__(self, home, monkeypatch):
        self.home, self.issuer, self.logs, self.generation = home, Issuer(), [], ("alice", "uid", ISSUER, 1)
        self.ports = RequestMailboxPorts(
            mailbox=self.issuer, verifier=None, issuer=None, deployed_issuer=lambda: ISSUER,
            account_generation=lambda: self.generation,
        )
        self.public = {}

        def log(level, area, event, **fields):
            self.logs.append((level, event, fields))

        self.service = SimpleNamespace(
            _home=home, _fs=None, _request_mailbox_ports=self.ports, _log=log, _invite_ttl_seconds=3600,
            _now=lambda: datetime.fromtimestamp(self.issuer.now / 1000, UTC),
            _require_acl_space=lambda org: SimpleNamespace(space_id="acl-" + org),
            _require_space=lambda org: SimpleNamespace(owner="user:alice"),
        )
        self.app = SimpleNamespace(owner="alice", mobe_home=home, _log=log, _request_mailbox_ports=self.ports)
        outer = self

        class Actors:
            def use_org(self, org):
                return self

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def org_request_policy_prepare(self, accept):
                current = outer.public.get(outer.space)
                return policy.RequestPolicyPlan(
                    outer.org, outer.space, "net-" + outer.org, "active", accept,
                    ISSUER if current else None, current, "enable",
                )

            def org_request_policy_commit(self, accept, *, issuer=None, mailbox_id=None, plan=None):
                outer.public[outer.space] = mailbox_id
                return {"org": outer.org, "accept": accept}

            def prune_if_unowned(self, org):
                pass

        monkeypatch.setattr(org_ipc, "_org_actors", lambda app: Actors())
        monkeypatch.setattr(org_ipc, "_request_service", lambda app: self.service)
        monkeypatch.setattr(org_ipc, "_access_changed", lambda app, kind, result, org=None: result)
        monkeypatch.setattr(account_invite, "_live_authority_key", lambda service, plan: PIN)
        monkeypatch.setattr(account_invite, "accepts_invitations", lambda fs, space_id: True)
        monkeypatch.setattr(policy, "_require_live_mailbox_authority", lambda *args: None)

    def invite(self, number):
        self.org, self.space = team(number), space(number)
        return open_invitation(account_invite.issue_for_account(self.app, self.org)["link"]).address.mailbox_id

    def enable(self, number, **options):
        from mobe.core.domain.cells.kinds.org.network.request.operations import ipc_org_request_policy_set

        self.org, self.space = team(number), space(number)
        return ipc_org_request_policy_set(self.app, {"org": self.org, "accept": True}, **options)

    def restart_and_sweep(self):
        upkeep = worker_module.mailbox_upkeep(self.home, self.ports, self.service._log, now_ms=lambda: self.issuer.now)
        upkeep()
        return upkeep


@pytest.fixture
def home(tmp_path, monkeypatch):
    return Authority(tmp_path, monkeypatch)


def fill(home, count=10):
    return [home.invite(number) for number in range(1, count + 1)]


def test_a_full_account_releases_its_oldest_idle_mailbox_and_retries_once(home):
    boxes = fill(home)
    home.issuer.now += 2 * HOUR
    assert home.invite(11) not in boxes
    assert home.issuer.closes == boxes[:1]
    assert len(home.issuer.creates) == 12
    assert invitation_box(home.home, space(1)) is None


def test_enabling_requests_also_releases_an_idle_invitation_mailbox(home):
    boxes = fill(home)
    home.issuer.now += 2 * HOUR
    assert home.enable(11)["accept"] is True
    assert home.issuer.closes == boxes[:1]


def test_mailboxes_with_active_invitations_are_never_released(home):
    fill(home)
    home.issuer.now += HOUR - 1000
    with pytest.raises(DaemonRequestError) as full:
        home.invite(11)
    assert full.value.code == "ORG_MAILBOX_LIMIT_REACHED"
    assert home.issuer.closes == []
    assert len(home.issuer.creates) == 11


def test_reclaim_gives_up_after_three_failed_closes(home):
    fill(home)
    home.issuer.now += 2 * HOUR
    home.issuer.close_error = MailboxUnauthorized("authority-unauthenticated")
    with pytest.raises(DaemonRequestError) as full:
        home.invite(11)
    assert full.value.code == "ORG_MAILBOX_LIMIT_REACHED"
    assert len(home.issuer.closes) == 3


def test_the_sweep_waits_a_day_after_the_last_invitation_expires(home):
    box = home.invite(1)
    home.issuer.now += HOUR + 23 * HOUR
    home.restart_and_sweep()
    assert home.issuer.closes == []
    assert home.invite(1) == box
    home.issuer.now += HOUR + DAY
    home.restart_and_sweep()
    assert home.issuer.closes == [box]
    assert invitation_box(home.home, space(1)) is None
    assert home.invite(1) != box


def test_the_first_sweep_clears_leftovers_but_not_public_mailboxes(home):
    home.enable(1)
    for number in (2, 2, 3):
        home.issuer.create_mailbox("invite:" + space(number))
    home.issuer.now += DAY
    upkeep = home.restart_and_sweep()
    assert home.issuer.closes == ["mbx-2"]
    assert upkeep() == 0
    assert home.issuer.closes == ["mbx-2", "mbx-3"]
    assert upkeep() > 0
    assert home.issuer.closes == ["mbx-2", "mbx-3", "mbx-4"]
    assert home.issuer.open == {"mbx-1"}
    home.issuer.create_mailbox("invite:" + space(4))
    home.issuer.now += DAY
    upkeep()
    assert "mbx-5" in home.issuer.open


def test_a_closing_mailbox_is_not_reused_and_the_close_is_retried(home):
    box = home.invite(1)
    home.issuer.now += 2 * DAY
    home.issuer.close_error = MailboxUnavailable("timeout").at("mailbox")
    home.restart_and_sweep()
    assert home.issuer.closes == [box]
    home.issuer.close_error = None
    fresh = home.invite(1)
    assert fresh != box
    home.restart_and_sweep()
    assert home.issuer.closes == [box, box]
    assert home.issuer.open == {fresh}
    assert invitation_box(home.home, space(1)).address.mailbox_id == fresh
    assert not list((home.home / "state/org/request-mailbox/releases").glob("*.json"))


def test_an_offline_issuer_stops_the_sweep_after_one_attempt(home):
    fill(home, 3)
    home.issuer.now += 2 * DAY
    home.issuer.close_error = MailboxUnavailable("issuer-unreachable")
    home.restart_and_sweep()
    assert len(home.issuer.closes) == 1


def test_a_release_between_lookup_and_issue_cannot_leave_a_dead_invitation(home, monkeypatch):
    old = home.invite(1)
    home.issuer.now += 2 * DAY
    real, ran = account_invite._live_authority_key, []

    def sweep_before_minting(service, plan):
        ran.append(plan)
        if len(ran) == 2:
            home.restart_and_sweep()
        return real(service, plan)

    monkeypatch.setattr(account_invite, "_live_authority_key", sweep_before_minting)
    fresh = home.invite(1)
    assert home.issuer.closes == [old]
    assert fresh != old and fresh in home.issuer.open


def test_an_invitation_issued_while_closing_starts_keeps_the_mailbox(home):
    box = home.invite(1)
    home.issuer.now += 2 * DAY
    assert home.invite(1) == box
    home.restart_and_sweep()
    assert home.issuer.closes == []


def test_a_damaged_ledger_is_skipped_and_does_not_stop_the_others(home):
    broken, healthy = fill(home, 2)
    path = next(p for p in (home.home / "state/org/request-mailbox/invitations").glob("*.json")
                if broken in p.read_text() or invitation_box(home.home, space(1)).address.mailbox_id == broken
                and p.name == _ledger_name(space(1)))
    path.write_text("{")
    home.issuer.now += 2 * DAY
    home.restart_and_sweep()
    assert home.issuer.closes == [healthy]


def _ledger_name(space_id):
    import hashlib

    return hashlib.sha256(space_id.encode()).hexdigest() + ".json"


def test_a_mailbox_the_issuer_already_dropped_counts_as_closed(home):
    box = home.invite(1)
    home.issuer.now += 2 * DAY
    home.issuer.close_error = MailboxNotFound("mailbox-not-found", remote_error="mailbox_not_found")
    home.restart_and_sweep()
    assert box not in home.issuer.records
    assert invitation_box(home.home, space(1)) is None


def test_a_saved_mailbox_closed_by_the_issuer_is_replaced_before_issuing(home):
    box = home.invite(1)
    home.issuer.open.clear()
    fresh = home.invite(1)
    assert fresh != box and fresh in home.issuer.open
    assert box not in home.issuer.records


def test_no_invitation_is_issued_when_the_saved_mailbox_cannot_be_checked(home):
    home.invite(1)
    before = invitation_box(home.home, space(1)).grants.keys()
    home.issuer.probe_error = MailboxUnavailable("network-unreachable")
    with pytest.raises(DaemonRequestError) as failed:
        home.invite(1)
    assert failed.value.code == "SERVICE_UNAVAILABLE"
    assert failed.value.data == {"phase": "mailbox", "reason": "unreachable"}
    assert invitation_box(home.home, space(1)).grants.keys() == before
    assert len(home.issuer.creates) == 1


def test_a_closed_public_mailbox_is_replaced_only_while_it_is_still_published(home):
    home.enable(1)
    home.issuer.open.clear()
    home.enable(1, replacing="mbx-other")
    assert home.public[space(1)] == "mbx-1" and len(home.issuer.creates) == 1
    home.enable(1, replacing="mbx-1")
    assert home.public[space(1)] == "mbx-2"
    assert read_private_mailbox(home.home, space(1))["mailboxId"] == "mbx-2"


def test_polling_reports_a_closed_public_mailbox_and_forgets_a_closed_private_one(home, monkeypatch):
    home.enable(1)
    box = home.invite(1)
    home.issuer.open.clear()
    from mobe.core.domain.cells.kinds.org.network.request.invitations import polling

    monkeypatch.setattr(polling, "read_request_mailbox_ref", lambda fs, sid: (ISSUER, "mbx-1"))
    monkeypatch.setattr(polling, "accepts_invitations", lambda fs, sid: True)
    counts = process_org_mailbox_once(
        home=home.home, fs=None, org="org", space_id=space(1), tailnet_id="net", ports=home.ports,
        now_ms=home.issuer.now + 1,
    )
    assert counts["closed_mailbox"] == "mbx-1"
    assert box not in home.issuer.records
    assert invitation_box(home.home, space(1)) is None


def test_the_worker_renews_a_closed_public_mailbox_at_most_once_an_hour(home):
    calls, clock = [], [0.0]
    renew = worker_module.maintain_public_address

    class Admission:
        def renew(self, org, mailbox_id):
            calls.append((org, mailbox_id))
            raise DaemonRequestError("RATE_LIMITED", "later", {"retryAfterMs": 1})

    home.app.org_request_admission = Admission()
    for moment in (0.0, 5.0, 3599.0, 3601.0):
        clock[0] = moment
        renew(home.app, "org", "mbx-1", clock=lambda: clock[0])
    assert calls == [("org", "mbx-1")] * 2


class PublishingAdmission:
    def __init__(self, *failures):
        self.calls, self.failures = [], list(failures)

    def _answer(self, *call):
        self.calls.append(call)
        code = self.failures.pop(0) if self.failures else None
        if code is not None:
            raise DaemonRequestError(code, "the address was not published")

    def renew(self, org, mailbox_id):
        self._answer("renew", org, mailbox_id)

    def publish_address(self, org):
        self._answer("publish", org)


def test_an_address_that_was_not_published_after_a_replacement_is_retried_hourly(home):
    clock = [0.0]
    admission = home.app.org_request_admission = PublishingAdmission("DAEMON_ERROR")
    worker_module.maintain_public_address(home.app, "org", "mbx-1", clock=lambda: clock[0])
    for moment in (5.0, 3599.0, 3601.0, 9000.0):
        clock[0] = moment
        worker_module.maintain_public_address(home.app, "org", None, clock=lambda: clock[0])
    assert admission.calls == [("renew", "org", "mbx-1"), ("publish", "org")]


@pytest.mark.parametrize("failure", [None, "ORG_REQUESTS_CLOSED"])
def test_each_daemon_run_checks_the_published_address_once(home, failure):
    admission = home.app.org_request_admission = PublishingAdmission(failure)
    for moment in (0.0, 5.0, 9000.0):
        worker_module.maintain_public_address(home.app, "org", None, clock=lambda moment=moment: moment)
    assert admission.calls == [("publish", "org")]
    worker_module.maintain_public_address(home.app, "org", "mbx-1", clock=lambda: 9001.0)
    assert admission.calls[1:] == [("renew", "org", "mbx-1")]


def test_the_worker_runs_the_upkeep_without_any_active_space():
    ran = threading.Event()
    worker = OrgRequestMailboxWorker(poll_org=lambda space_id: None, poll_interval_seconds=0.01, upkeep=ran.set)
    worker.start()
    try:
        assert ran.wait(2)
    finally:
        worker.stop()


def _mark_for_deletion(home, number):
    from mobe.core.domain.cells.kinds.org.network.request.invitations.upkeep import mark_deleted_org

    with mailbox_space_lock(home.home, space(number)):
        mark_deleted_org(home.home, space(number))


def test_wake_during_upkeep_runs_the_new_marker_before_the_hourly_sweep(home):
    first, idle = fill(home, 2)
    upkeep = worker_module.mailbox_upkeep(home.home, home.ports, home.service._log, now_ms=lambda: home.issuer.now)
    scanned, leave_upkeep, closed = threading.Event(), threading.Event(), threading.Event()

    def round_upkeep():
        delay = upkeep()
        if not scanned.is_set():
            scanned.set()
            assert leave_upkeep.wait(4)
        if home.issuer.closes:
            closed.set()
        return delay

    worker = OrgRequestMailboxWorker(poll_org=lambda _: None, poll_interval_seconds=60, upkeep=round_upkeep)
    worker.start()
    try:
        assert scanned.wait(2)
        home.issuer.now += HOUR + DAY
        _mark_for_deletion(home, 1)
        worker._wake_event.set()
        leave_upkeep.set()
        assert closed.wait(2)
        assert home.issuer.closes == [first]
        assert idle in home.issuer.open
    finally:
        leave_upkeep.set()
        worker.stop()


def test_mailbox_only_rounds_keep_the_registry_check_on_its_poll_interval(home, monkeypatch):
    mailboxes = fill(home, 2)
    for number in (1, 2):
        _mark_for_deletion(home, number)
    now = 0.0
    registry_checks = []
    reregistration = SimpleNamespace(check=lambda: registry_checks.append(now))
    monkeypatch.setattr(worker_module, "registry_lifecycle", lambda _: SimpleNamespace(
        reregistration=reregistration, account_records=SimpleNamespace(check=lambda: None),
    ))
    monkeypatch.setattr(worker_module, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(worker_module, "_discover_active_spaces", lambda _: set())
    monkeypatch.setattr(OrgRequestMailboxWorker, "start", lambda _: None)
    monkeypatch.setattr(OrgRequestMailboxWorker, "_generation_changed", lambda _: False)

    worker = worker_module.start_org_request_mailbox_worker_for_app(home.app)
    assert worker is not None
    assert worker._upkeep() == 0
    now = 0.25
    worker._upkeep()
    assert sorted(home.issuer.closes) == sorted(mailboxes)
    assert registry_checks == [0.0]

    now = 4.9
    assert worker._upkeep() == pytest.approx(0.1)
    now = 5.0
    worker._upkeep()
    assert registry_checks == [0.0, 5.0]


@pytest.mark.parametrize("reclaim", [False, True])
def test_a_damaged_marker_is_recovered_from_a_held_mailbox(home, reclaim):
    from mobe.core.domain.cells.kinds.org.network.request.invitations import upkeep

    mailbox = home.invite(1)
    _mark_for_deletion(home, 1)
    marker = upkeep._marker_path(home.home, mailbox)
    marker.write_text("{broken", encoding="utf-8")

    if reclaim:
        assert upkeep.reclaim_one(home.home, home.ports, home.service._log, home.issuer.now)
    else:
        home.restart_and_sweep()
    assert home.issuer.closes == [mailbox]
    assert not marker.exists()
    assert invitation_box(home.home, space(1)) is None


def test_an_unmatched_damaged_marker_is_retained_and_warns_at_most_hourly(home, monkeypatch):
    from mobe.core.domain.cells.kinds.org.network.request.invitations import upkeep

    mailbox = home.invite(1)
    _mark_for_deletion(home, 1)
    marker = upkeep._marker_path(home.home, mailbox)
    marker.write_text("{broken", encoding="utf-8")
    other = home.invite(2)
    home.issuer.records.pop(mailbox)
    monkeypatch.setattr(upkeep, "_unmatched_warning_due", 0.0, raising=False)
    now = 0.0
    sweep = upkeep.mailbox_upkeep(home.home, home.ports, home.service._log, clock=lambda: now)
    sweep()
    assert home.logs == [("warn", "org.mailbox.release_failed", {"phase": "local-state", "reason": "marker-unmatched"})]
    assert sweep() == 5.0
    now = 5.0
    assert sweep() == 10.0
    assert len(home.logs) == 1
    sweep = upkeep.mailbox_upkeep(home.home, home.ports, home.service._log, clock=lambda: now)
    assert sweep() == 5.0
    assert len(home.logs) == 1
    now = 3600.0
    assert sweep() > 0
    assert marker.exists()
    assert home.issuer.closes == []
    assert other in home.issuer.open
    assert len(home.logs) == 2 and home.logs[0] == home.logs[1]


def test_a_temporary_marker_read_error_retries_before_the_hourly_scan(home, monkeypatch):
    from mobe.core.domain.cells.kinds.org.network.request.invitations import upkeep
    from mobe.core.domain.cells.kinds.org.network.request.store import MailboxStoreError

    mailbox = home.invite(1)
    _mark_for_deletion(home, 1)
    marker = upkeep._marker_path(home.home, mailbox)
    reads = []
    now = 0.0
    read = upkeep._read_json

    def temporary_error(path):
        if path == marker:
            reads.append(now)
            if now == 0.0:
                raise MailboxStoreError("private mailbox record unreadable")
        return read(path)

    monkeypatch.setattr(upkeep, "_read_json", temporary_error)
    monkeypatch.setattr(upkeep, "_unmatched_warning_due", 0.0, raising=False)
    monkeypatch.setattr(home.issuer, "local_mailboxes", lambda: ())
    sweep = upkeep.mailbox_upkeep(home.home, home.ports, home.service._log, clock=lambda: now)
    assert sweep() == 5.0
    now = 1.0
    assert sweep() == 4.0
    assert reads == [0.0]
    now = 5.0
    sweep()
    assert reads == [0.0, 5.0]
    assert home.issuer.closes == [mailbox]
    assert not marker.exists()


def test_a_four_second_close_finishes_on_first_attempt_and_polls_between_closes(home, monkeypatch):
    from mobe.core.domain.cells.kinds.org.network.request.invitations.upkeep import _markers

    old = fill(home, 2)
    for number in (1, 2):
        _mark_for_deletion(home, number)
    home.invite(3)
    order = []
    settled = threading.Event()
    close = home.issuer.close_mailbox

    def slow_issuer(box, *, timeout):
        order.append("close")
        assert timeout >= 4
        if len(home.issuer.closes) == 0:
            assert not worker.stop_event.wait(4)
        return close(box, timeout=timeout)

    def log(level, area, event, **fields):
        if event == "org.mailbox.released" and not any(_markers(home.home)):
            settled.set()

    monkeypatch.setattr(home.issuer, "close_mailbox", slow_issuer)
    upkeep = worker_module.mailbox_upkeep(home.home, home.ports, log, now_ms=lambda: home.issuer.now)
    worker = OrgRequestMailboxWorker(poll_org=lambda _: order.append("poll"), poll_interval_seconds=0.02, upkeep=upkeep)
    worker.resume_org(space(3))
    worker.start()
    try:
        assert settled.wait(8)
        assert order[:4] == ["poll", "close", "poll", "close"]
        assert sorted(home.issuer.closes) == sorted(old)
    finally:
        worker.stop()


def test_restart_replays_an_interrupted_close_with_zero_active_spaces(home, monkeypatch):
    from mobe.core.domain.cells.kinds.org.network.request.invitations.upkeep import releasing

    old = home.invite(1)
    _mark_for_deletion(home, 1)
    entered, interrupted, settled = threading.Event(), threading.Event(), threading.Event()

    def lose_the_reply():
        home.issuer.open.discard(old)
        entered.set()
        assert interrupted.wait(4)
        raise MailboxUnavailable("timeout")

    home.issuer.before_close = lose_the_reply
    start = worker_module.start_org_request_mailbox_worker_for_app
    first = start(home.app)
    assert first is not None
    try:
        assert entered.wait(2)
        first.stop(timeout=0)
    finally:
        interrupted.set()
        first.stop()
    assert releasing(home.home, old)
    assert old in home.issuer.records
    assert any(event == "org.mailbox.release_failed" for _, event, _ in home.logs)
    home.issuer.before_close = None

    def log(level, area, event, **fields):
        if event == "org.mailbox.released":
            settled.set()

    monkeypatch.setattr(home.app, "_log", log)
    restarted = start(home.app)
    assert restarted is not None
    try:
        assert settled.wait(2)
        assert home.issuer.closes == [old, old]
        assert not releasing(home.home, old)
        assert invitation_box(home.home, space(1)) is None
    finally:
        restarted.stop()


def test_pending_closes_retry_independently_and_leave_a_replacement_alone(home, monkeypatch):
    old, other = fill(home, 2)
    for number in (1, 2):
        _mark_for_deletion(home, number)
    home.issuer.now += HOUR
    fresh = home.invite(1)
    close = home.issuer.close_mailbox
    clock = 100.0

    def fail_twice(box, *, timeout):
        if box == old and home.issuer.closes.count(old) < 2:
            home.issuer.closes.append(box)
            raise MailboxUnavailable("timeout")
        return close(box, timeout=timeout)

    monkeypatch.setattr(home.issuer, "close_mailbox", fail_twice)
    upkeep = worker_module.mailbox_upkeep(
        home.home, home.ports, home.service._log, now_ms=lambda: home.issuer.now, clock=lambda: clock,
    )
    assert upkeep() == 0
    assert len(home.issuer.closes) == 1
    assert upkeep() == 5
    assert sorted(home.issuer.closes) == sorted([old, other])
    clock += 4
    assert upkeep() == 1
    assert len(home.issuer.closes) == 2
    clock += 1
    assert upkeep() == 10
    assert home.issuer.closes[-1] == old
    clock += 10
    assert upkeep() > 0
    assert home.issuer.closes.count(old) == 3
    assert home.issuer.open == {fresh}
    assert invitation_box(home.home, space(1)).address.mailbox_id == fresh
    failed_rows = [fields for _, event, fields in home.logs if event == "org.mailbox.release_failed"]
    assert failed_rows == [{"phase": "mailbox", "reason": "timeout"}] * 2


def test_contended_space_lock_defers_only_that_mailbox_without_warning(home):
    old = home.invite(1)
    _mark_for_deletion(home, 1)
    upkeep = worker_module.mailbox_upkeep(home.home, home.ports, home.service._log)
    with mailbox_space_lock(home.home, space(1)):
        delay = upkeep()
        assert 0 < delay <= 1
        assert home.issuer.closes == []
    assert not [event for _, event, _ in home.logs if event == "org.mailbox.release_failed"]
    assert home.issuer.open == {old}


@pytest.mark.parametrize("damaged", [False, True])
def test_close_recovers_after_the_settlement_lock_was_busy(home, monkeypatch, damaged):
    from mobe.core.domain.cells.kinds.org.network.request.invitations.upkeep import _marker_path, releasing

    home.enable(1)
    old = home.public[space(1)]
    _mark_for_deletion(home, 1)
    if damaged:
        _marker_path(home.home, old).write_text("{broken", encoding="utf-8")
    clock = 100.0
    upkeep = worker_module.mailbox_upkeep(home.home, home.ports, home.service._log, clock=lambda: clock)
    close = home.issuer.close_mailbox

    def close_if_held(box, *, timeout):
        if box not in home.issuer.records:
            raise MailboxCapabilityMissing("capability-missing")
        return close(box, timeout=timeout)

    monkeypatch.setattr(home.issuer, "close_mailbox", close_if_held)
    with ExitStack() as locks:
        home.issuer.before_close = lambda: locks.enter_context(mailbox_space_lock(home.home, space(1)))
        assert 0 < upkeep() <= 1
        assert home.issuer.closes == [old]
        assert releasing(home.home, old)
        assert not [event for _, event, _ in home.logs if event == "org.mailbox.release_failed"]
    home.issuer.before_close = None
    home.enable(1)
    fresh = home.public[space(1)]
    assert fresh != old
    clock += 1
    upkeep()
    assert home.issuer.closes == [old]
    assert not releasing(home.home, old)
    assert read_private_mailbox(home.home, space(1))["mailboxId"] == fresh
    assert home.issuer.open == {fresh}


SECRET = "bearer-secret-in-the-message"


@pytest.mark.parametrize(("error", "code", "data"), [
    (MailboxUnavailable("timeout").at("token"), "SERVICE_UNAVAILABLE", {"phase": "token", "reason": "timeout"}),
    (MailboxUnavailable("issuer-unreachable").at("discovery"), "SERVICE_UNAVAILABLE",
     {"phase": "discovery", "reason": "unreachable"}),
    (MailboxUnavailable("server-error"), "SERVICE_UNAVAILABLE", {"phase": "mailbox", "reason": "unreachable"}),
    (MailboxUnavailable("response-invalid"), "SERVICE_UNAVAILABLE",
     {"phase": "mailbox", "reason": "invalid-response"}),
    (MailboxUnavailable("a-label-added-later"), "SERVICE_UNAVAILABLE", {"phase": "mailbox", "reason": "refused"}),
    (MailboxPrincipalMismatch("identity-changed"), "IDENTITY_CONFLICT", None),
    (RuntimeError(SECRET), "SERVICE_UNAVAILABLE", {"phase": "daemon", "reason": "unexpected"}),
])
@pytest.mark.parametrize("method", ["org.invite", "org.request_policy.set"])
def test_creation_failures_name_the_step_through_the_declared_contract(home, error, code, data, method):
    home.issuer.create_error = error
    home.org, home.space = team(1), space(1)
    if method == "org.invite":
        params = {"org": home.org, "verifyAccount": True}
    else:
        from mobe.core.domain.cells.kinds.org.network.request.operations import ipc_org_request_policy_set

        params = {"org": home.org, "accept": True}
        home.app.org_request_admission = SimpleNamespace(
            set_policy=lambda org, accept: ipc_org_request_policy_set(home.app, {"org": org, "accept": accept}))
    with pytest.raises(DaemonRequestError) as failed:
        METHOD_REGISTRY.invoke(home.app, method, params)
    assert (failed.value.code, failed.value.data) == (code, data)
    recorded = json.dumps([fields for _, event, fields in home.logs if event == "org.mailbox.failed"])
    assert SECRET not in recorded + str(failed.value) and home.org not in recorded
    if data:
        [fields] = [fields for _, event, fields in home.logs if event == "org.mailbox.failed"]
        assert {"phase": fields["phase"], "reason": fields["reason"]} == data
        assert fields.get("errorClass") == ("RuntimeError" if data["phase"] == "daemon" else None)


def test_a_damaged_local_ledger_is_reported_as_local(home):
    home.invite(1)
    ledger = home.home / "state/org/request-mailbox/invitations" / _ledger_name(space(1))
    ledger.write_text("{")
    with pytest.raises(DaemonRequestError) as failed:
        home.invite(1)
    assert failed.value.data == {"phase": "local-state", "reason": "unavailable"}


def test_an_unreachable_authority_keeps_its_own_error(home, monkeypatch):
    def refuse(*args):
        raise OrgNetworkError("AUTHORITY_UNREACHABLE", "authority offline")

    monkeypatch.setattr(policy, "_require_live_mailbox_authority", refuse)
    with pytest.raises(DaemonRequestError) as failed:
        home.enable(1)
    assert failed.value.code == "AUTHORITY_UNREACHABLE"


def test_registration_still_replaces_an_expired_ledger(tmp_path):
    first = AccountInvitation.create(OrgAddressV2(space(1), ISSUER, "mbx-a", PIN), NOW + HOUR)
    second = AccountInvitation.create(OrgAddressV2(space(1), ISSUER, "mbx-b", PIN), NOW + 3 * HOUR)
    with mailbox_space_lock(tmp_path, space(1)):
        register_invitation(tmp_path, first, tailnet_id="net", now_ms=NOW)
        register_invitation(tmp_path, second, tailnet_id="net", now_ms=NOW + 2 * HOUR)
    assert invitation_box(tmp_path, space(1)).address.mailbox_id == "mbx-b"
