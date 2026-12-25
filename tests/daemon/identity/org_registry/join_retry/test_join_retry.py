"""Background join retries after sign-in: backoff, terminal answers, fences and local state."""

from types import SimpleNamespace

import pytest

from mobe.core.app.daemon_wiring.onboarding import org_registry
from mobe.identity import (
    MailboxPrincipal,
    OrgRegistryNotLoggedIn,
    OrgRegistryRateLimited,
    OrgRegistryUnavailable,
)
from mobe.kernel import DaemonRequestError

from ..test_org_registry_discovery import ORG_ID
from ..test_org_registry_lifecycle import OTHER_ID, harness, record

JOINED = {"spaceId": ORG_ID}
REFUSED = [
    "ORG_REQUESTS_CLOSED", "MEMBER_CONFLICT", "MEMBER_UNKNOWN", "MEMBER_REVOKED",
    "ORG_ACTION_NOT_AUTHORIZED", "ORG_REQUEST_OWNER_UNSUPPORTED",
]
TEMPORARY = [
    "REQUEST_EXPIRED", "RATE_LIMITED", "SERVICE_UNAVAILABLE", "ORG_REGISTRY_UNAVAILABLE",
    "ORG_REQUEST_AUTHORITY_CHANGED", "SOMETHING_NEW",
]


def answer(code, retry_after_ms=None):
    data = None if retry_after_ms is None else {"retryAfterMs": retry_after_ms}
    return DaemonRequestError(code, "controlled answer", data)


def pending(retry_after_ms=1000):
    return answer("REQUEST_PENDING", retry_after_ms)


class Clock:
    """Stands for both the monotonic clock and the daemon stop event; waiting only advances it."""

    def __init__(self):
        self.now = 0.0
        self.waits = []
        self.stopped = False
        self.on_wait = lambda: None

    def monotonic(self):
        return self.now

    def is_set(self):
        return self.stopped

    def set(self):
        self.stopped = True

    def wait(self, timeout=None):
        if not self.stopped:
            self.waits.append(timeout)
            self.now += timeout
            self.on_wait()
        if len(self.waits) > 40:
            self.stopped = True
        return self.stopped


class World:
    def __init__(self, monkeypatch, outcomes, *, spread=0.0, rows=None):
        rows = rows or [record(default=True, address="first-address")]
        self.left, self.local = [], {}
        self.lifecycle, self.registry, _ = harness(monkeypatch, rows=rows, left=self.left)
        self.clock = self.lifecycle.app.stop_event = Clock()
        self.outcomes = list(outcomes)
        self.addresses, self.reads = [], []
        self.lifecycle.admission.request = self.request
        self.registry.get_join_address = self.read
        self.reading = lambda _org_id: "first-address"
        monkeypatch.setattr(org_registry, "local_organizations", lambda _, **__: self.local)
        monkeypatch.setattr(org_registry, "time", self.clock)
        monkeypatch.setattr(org_registry, "random", SimpleNamespace(random=lambda: spread), raising=False)

    def request(self, address, **_kwargs):
        self.addresses.append(address)
        if not self.outcomes:
            self.clock.set()
            raise answer("SERVICE_UNAVAILABLE")
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def read(self, org_id):
        self.reads.append(org_id)
        return self.reading(org_id)

    def settle_membership(self, change):
        if change == "left":
            self.left.append(ORG_ID)
        else:
            self.local[ORG_ID] = SimpleNamespace(
                name="group-dm", attached=change == "attached",
                seat="removed" if change == "removed" else "active",
            )

    def run(self):
        self.lifecycle.discover(before_join=lambda: None)
        return self

    def events(self, name):
        return [fields for _, _, event, fields in self.lifecycle.app.logs if event == name]

    def failed(self):
        return [fields["code"] for fields in self.events("org.request.failed")]


def test_a_request_that_expired_before_the_owner_came_online_is_sent_again(monkeypatch):
    world = World(monkeypatch, [pending(), answer("REQUEST_EXPIRED"), pending(), JOINED]).run()

    assert len(world.addresses) == 4
    assert world.clock.waits == pytest.approx([1, 30, 1])
    assert world.events("org.request.joined") == [{"orgId": ORG_ID}]


@pytest.mark.parametrize("code", REFUSED)
def test_an_explicit_refusal_asks_only_once(monkeypatch, code):
    world = World(monkeypatch, [answer(code)]).run()

    assert len(world.addresses) == 1
    assert world.clock.waits == []
    assert world.failed() == [code]


@pytest.mark.parametrize("code", REFUSED)
def test_an_explicit_refusal_ends_a_retry(monkeypatch, code):
    world = World(monkeypatch, [answer("SERVICE_UNAVAILABLE"), answer(code)]).run()

    assert len(world.addresses) == 2
    assert world.clock.waits == pytest.approx([30])
    assert world.failed() == ["SERVICE_UNAVAILABLE", code]


@pytest.mark.parametrize("outcome", [
    *(answer(code) for code in TEMPORARY),
    RuntimeError("controlled"),
    OrgRegistryUnavailable("server-error"),
    {"spaceId": OTHER_ID},
], ids=[*TEMPORARY, "unexpected-exception", "registry-outage", "another-space"])
def test_every_other_answer_is_retried(monkeypatch, outcome):
    world = World(monkeypatch, [outcome, JOINED]).run()

    assert len(world.addresses) == 2
    assert world.clock.waits == pytest.approx([30])
    assert world.events("org.request.joined") == [{"orgId": ORG_ID}]


@pytest.mark.parametrize("spread", [0.0, 0.5, 0.999])
def test_backoff_doubles_to_one_hour_and_the_spread_only_adds(monkeypatch, spread):
    world = World(monkeypatch, [answer("SERVICE_UNAVAILABLE")] * 10 + [JOINED], spread=spread).run()

    bases = [30, 60, 120, 240, 480, 960, 1920, 3600, 3600, 3600]
    assert world.clock.waits == pytest.approx([base * (1 + spread / 2) for base in bases])


def test_a_longer_wait_asked_by_the_service_is_kept(monkeypatch):
    world = World(monkeypatch, [answer("RATE_LIMITED", 7_200_000), answer("RATE_LIMITED", 1), JOINED], spread=0.5).run()

    assert world.clock.waits == pytest.approx([9000, 75])


def test_a_rate_limited_address_read_keeps_the_asked_wait(monkeypatch):
    world = World(monkeypatch, [answer("SERVICE_UNAVAILABLE"), JOINED])
    reads = iter([OrgRegistryRateLimited(retry_after_ms=600_000), "first-address"])

    def reading(_org_id):
        value = next(reads)
        if isinstance(value, Exception):
            raise value
        return value

    world.reading = reading
    world.run()

    assert world.clock.waits == pytest.approx([30, 600])
    assert len(world.addresses) == 2


def test_pending_keeps_its_own_interval_and_starts_backoff_over(monkeypatch):
    outcomes = [
        answer("SERVICE_UNAVAILABLE"), answer("SERVICE_UNAVAILABLE"),
        pending(5000), pending(5000), pending(5000),
        answer("SERVICE_UNAVAILABLE"), JOINED,
    ]
    world = World(monkeypatch, outcomes, spread=0.5).run()

    assert world.clock.waits == pytest.approx([37.5, 75, 5, 5, 5, 37.5])
    assert world.reads == [ORG_ID] * 3


@pytest.mark.parametrize("change", ["attached", "left", "removed"])
def test_a_membership_settled_during_the_wait_is_not_requested_again(monkeypatch, change):
    world = World(monkeypatch, [answer("SERVICE_UNAVAILABLE")])
    world.clock.on_wait = lambda: world.settle_membership(change)
    world.run()

    assert len(world.addresses) == 1
    assert world.reads == []
    assert world.clock.waits == pytest.approx([30])
    assert world.failed() == ["SERVICE_UNAVAILABLE"]


@pytest.mark.parametrize("change", ["attached", "left", "removed"])
def test_pending_poll_stops_if_local_membership_settles(monkeypatch, change):
    """Expected red at the request count when a pending poll skips the local state check."""
    world = World(monkeypatch, [pending(), JOINED])
    world.clock.on_wait = lambda: world.settle_membership(change)
    world.run()

    assert world.clock.waits == pytest.approx([1])
    assert world.reads == []
    assert len(world.addresses) == 1


def test_a_retry_uses_the_address_read_again(monkeypatch):
    world = World(monkeypatch, [answer("SERVICE_UNAVAILABLE"), pending(), JOINED])
    world.reading = lambda _org_id: "second-address"
    world.run()

    assert world.addresses == ["first-address", "second-address", "second-address"]


def test_a_withdrawn_address_ends_as_requests_closed(monkeypatch):
    world = World(monkeypatch, [answer("SERVICE_UNAVAILABLE")])
    world.reading = lambda _org_id: None
    world.run()

    assert len(world.addresses) == 1
    assert world.failed() == ["SERVICE_UNAVAILABLE", "ORG_REQUESTS_CLOSED"]


def test_a_failed_address_read_is_retried(monkeypatch):
    world = World(monkeypatch, [answer("SERVICE_UNAVAILABLE"), JOINED])
    reads = []

    def reading(_org_id):
        reads.append(True)
        if len(reads) == 1:
            raise OrgRegistryUnavailable("server-error")
        return "second-address"

    world.reading = reading
    world.run()

    assert world.clock.waits == pytest.approx([30, 60])
    assert world.addresses == ["first-address", "second-address"]


def test_a_sidecar_that_did_not_start_is_started_again(monkeypatch):
    world = World(monkeypatch, [JOINED])
    starts = []

    def start():
        starts.append(True)
        if len(starts) == 1:
            raise RuntimeError("controlled")

    world.lifecycle.app._start_forwarding_supervisor = start
    world.run()

    assert len(starts) == 2
    assert world.addresses == ["first-address"]


def two_organizations():
    return [record(default=True, address="first-address"), record(OTHER_ID, address="group-address")]


def test_one_organization_in_backoff_does_not_delay_another(monkeypatch):
    outcomes = [answer("SERVICE_UNAVAILABLE"), pending(), {"spaceId": OTHER_ID}, JOINED]
    world = World(monkeypatch, outcomes, rows=two_organizations()).run()

    assert world.addresses == ["first-address", "group-address", "group-address", "first-address"]
    assert world.clock.waits == pytest.approx([1, 29])
    assert world.events("org.request.joined") == [{"orgId": OTHER_ID}, {"orgId": ORG_ID}]


@pytest.mark.parametrize("code", ["IDENTITY_CONFLICT", "IDENTITY_UNBOUND", "NOT_LOGGED_IN", "PRINCIPAL_MISMATCH"])
def test_a_lost_identity_ends_the_whole_round(monkeypatch, code):
    first = World(monkeypatch, [answer(code)], rows=two_organizations()).run()
    assert first.addresses == ["first-address"]
    assert first.failed() == [code]

    later = World(monkeypatch, [answer("SERVICE_UNAVAILABLE"), pending(), answer(code)], rows=two_organizations()).run()
    assert later.addresses == ["first-address", "group-address", "group-address"]
    assert later.clock.waits == pytest.approx([1])


def test_a_signed_out_address_read_ends_the_round(monkeypatch):
    world = World(monkeypatch, [answer("SERVICE_UNAVAILABLE")])

    def signed_out(_org_id):
        raise OrgRegistryNotLoggedIn("not-logged-in")

    world.reading = signed_out
    world.run()

    assert len(world.addresses) == 1
    assert world.failed() == ["SERVICE_UNAVAILABLE", "NOT_LOGGED_IN"]
    assert world.clock.waits == pytest.approx([30])


def test_another_sign_in_during_the_wait_stops_the_retry(monkeypatch):
    world = World(monkeypatch, [answer("SERVICE_UNAVAILABLE")])
    original = world.lifecycle.admission.principal()

    def switch():
        changed = MailboxPrincipal(original.issuer, original.uid, original.owner, original.generation + 1)
        world.lifecycle.admission.principal = lambda: changed

    world.clock.on_wait = switch
    world.run()

    assert len(world.addresses) == 1
    assert world.reads == []
    assert world.failed() == ["SERVICE_UNAVAILABLE", "IDENTITY_CONFLICT"]


def test_stopping_the_daemon_ends_the_backoff(monkeypatch):
    world = World(monkeypatch, [answer("SERVICE_UNAVAILABLE")])
    world.clock.on_wait = world.clock.set
    world.run()

    assert len(world.addresses) == 1
    assert world.clock.waits == pytest.approx([30])
    assert world.reads == []
    assert world.failed() == ["SERVICE_UNAVAILABLE"]


def test_a_repeated_failure_is_logged_once_per_round(monkeypatch):
    outcomes = [
        answer("SERVICE_UNAVAILABLE"), answer("SERVICE_UNAVAILABLE"), answer("RATE_LIMITED", 1),
        answer("SERVICE_UNAVAILABLE"), answer("RATE_LIMITED", 1), pending(),
        answer("SERVICE_UNAVAILABLE"), JOINED,
    ]
    world = World(monkeypatch, outcomes).run()

    assert len(world.addresses) == 8
    assert world.failed() == ["SERVICE_UNAVAILABLE", "RATE_LIMITED"]
