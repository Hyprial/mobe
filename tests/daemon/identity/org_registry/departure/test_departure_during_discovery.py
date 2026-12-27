"""An organization left while a discovery pass runs is neither registered nor joined again (#2784).

The whole pass is real. The registry keeps member rows as the server does, and a
departure does what the daemon does: commit first, then delete the own row.
"""

from threading import Thread
from types import SimpleNamespace

import pytest

from mobe.kernel import DaemonRequestError

from ..join_retry.test_join_retry import Clock
from ..test_org_registry_discovery import ORG_ID
from ..test_org_registry_lifecycle import OTHER_ID, WatchedRowLock, harness, record


class _Pass:
    """The account's attached default organization and one more, ``OTHER_ID``."""

    def __init__(self, monkeypatch, *, seat: str | None = "active", registered=True, address=None) -> None:
        from mobe.core.app.daemon_wiring.onboarding import org_registry

        self.left: set[str] = set()
        self.local = {ORG_ID: SimpleNamespace(name="group-default", seat="active", attached=True)}
        if seat is not None:
            self.local[OTHER_ID] = SimpleNamespace(name="group-other", seat=seat, attached=True)
        rows = [record(default=True)] + ([record(OTHER_ID, address=address)] if registered else [])
        self.lifecycle, self.registry, self.calls = harness(monkeypatch, rows=rows, local=self.local)
        monkeypatch.setattr(org_registry, "left_organization_ids", lambda _: set(self.left))
        monkeypatch.setattr(org_registry, "local_organizations", lambda _, **__: dict(self.local))
        self.members = {ORG_ID, OTHER_ID} if seat is not None else {ORG_ID}
        self.written: list[str] = []
        self.registry.upsert_self = self.write
        self.registry.delete_self = self.members.discard

    def write(self, org_id: str) -> None:
        self.written.append(org_id)
        self.members.add(org_id)

    def leave(self) -> None:
        self.left.add(OTHER_ID)
        self.members.discard(OTHER_ID)

    def removed_by_an_admin(self) -> None:
        self.local[OTHER_ID] = SimpleNamespace(name="group-other", seat="removed", attached=False)
        self.members.discard(OTHER_ID)

    def during(self, owner, name, action) -> None:
        """Run ``action`` once, just before the pass gets the answer of ``name``."""

        answer, waiting = getattr(owner, name), [action]

        def call(*args, **kwargs):
            if waiting:
                waiting.pop()()
            return answer(*args, **kwargs)

        setattr(owner, name, call)

    def requests(self) -> list:
        return [call for call in self.calls if isinstance(call, tuple) and call[0] == "request"]


@pytest.mark.parametrize("departure", ["leave", "removed_by_an_admin"])
def test_a_departure_before_the_member_row_write_is_kept(monkeypatch, departure):
    run = _Pass(monkeypatch)
    run.during(run.lifecycle.admission, "claim_and_create_default_org", getattr(run, departure))
    run.lifecycle.discover()
    assert run.members == {ORG_ID}
    assert run.written == [ORG_ID]


@pytest.mark.parametrize("departure", ["leave", "removed_by_an_admin"])
@pytest.mark.parametrize("registered", [True, False])
def test_a_departure_during_the_member_row_write_takes_the_row_back(monkeypatch, departure, registered):
    run = _Pass(monkeypatch, registered=registered)
    run.registry.get_join_address = lambda _: "published"

    def upsert(org_id):
        if org_id == OTHER_ID:
            getattr(run, departure)()
        run.members.add(org_id)

    run.registry.upsert_self = upsert
    run.lifecycle.discover()
    assert run.members == {ORG_ID}


def test_a_departure_while_the_address_is_read_is_kept(monkeypatch):
    run = _Pass(monkeypatch, registered=False)
    run.registry.get_join_address = lambda _: "published"
    run.during(run.registry, "get_join_address", run.leave)
    run.lifecycle.discover()
    assert run.members == {ORG_ID}
    assert run.written == [ORG_ID]


@pytest.mark.parametrize("moment", ["before", "at the last step"])
def test_a_left_organization_is_not_asked_to_join_again(monkeypatch, moment):
    run = _Pass(monkeypatch, seat=None, address="group-address")
    if moment == "before":
        run.during(run.lifecycle.admission, "claim_and_create_default_org", run.leave)
    else:
        run.during(run.lifecycle.app, "_start_forwarding_supervisor", run.leave)
    run.lifecycle.discover(before_join=lambda: None)
    assert run.requests() == []
    assert run.members == {ORG_ID}


@pytest.mark.parametrize("departure", ["leave", "removed_by_an_admin"])
@pytest.mark.parametrize("moment", ["address_read", "sidecar_start"])
def test_a_departure_during_retry_prevents_another_request(monkeypatch, departure, moment):
    """Without the final departure check, the retry sends to the refreshed address."""
    from mobe.core.app.daemon_wiring.onboarding import org_registry

    run = _Pass(monkeypatch, seat=None, address="group-address")
    run.members.add(OTHER_ID)
    app = run.lifecycle.app
    clock = app.stop_event = Clock()
    monkeypatch.setattr(org_registry, "time", clock)
    monkeypatch.setattr(org_registry, "random", SimpleNamespace(random=lambda: 0.0))
    run.registry.get_join_address = lambda _: "refreshed-address"
    requests_at_departure = []

    def depart():
        requests_at_departure.append(run.requests())
        getattr(run, departure)()

    def request(address, **_kwargs):
        run.calls.append(("request", address))
        if len(run.requests()) == 1:
            if moment == "address_read":
                run.during(run.registry, "get_join_address", depart)
            else:
                run.during(app, "_start_forwarding_supervisor", depart)
            raise DaemonRequestError("REQUEST_EXPIRED", "controlled expiry")
        return {"spaceId": OTHER_ID}

    run.lifecycle.admission.request = request
    run.lifecycle.discover(before_join=lambda: None)

    first_request = [("request", "group-address")]
    assert requests_at_departure == [first_request]
    assert run.requests() == first_request
    assert run.members == {ORG_ID}
    assert clock.waits == [30]
    assert not clock.is_set()
    assert app.logs == [
        ("warn", "org", "org.request.failed", {"orgId": OTHER_ID, "code": "REQUEST_EXPIRED"}),
    ]


def test_a_pending_request_is_not_repeated_after_leaving(monkeypatch):
    run = _Pass(monkeypatch, seat=None, address="group-address")
    asked = []

    def request(address, **_kwargs):
        asked.append(address)
        run.leave()
        if len(asked) > 1:
            return {"spaceId": OTHER_ID}
        raise DaemonRequestError("REQUEST_PENDING", "pending", {"requestId": "request-1", "retryAfterMs": 1})

    run.lifecycle.admission.request = request
    run.lifecycle.discover(before_join=lambda: None)
    assert asked == ["group-address"]


def test_a_left_organization_is_not_activated(monkeypatch):
    from mobe.core.app.daemon_wiring.onboarding import org_registry

    activated = []

    def activate(_admission, _registry, row, _principal, _replica):
        activated.append(row.org_id)
        return False

    monkeypatch.setattr(org_registry, "activate_authority", activate)
    run = _Pass(monkeypatch)
    run.during(run.lifecycle.admission, "claim_and_create_default_org", run.leave)
    run.lifecycle.discover()
    assert activated == [ORG_ID]


def test_a_row_that_could_not_be_taken_back_goes_with_the_next_pass(monkeypatch):
    from mobe.identity import OrgRegistryUnavailable

    run = _Pass(monkeypatch)

    def upsert(org_id):
        if org_id == OTHER_ID:
            run.leave()
        run.members.add(org_id)

    def unavailable(_org_id):
        raise OrgRegistryUnavailable("network-unreachable")

    run.registry.upsert_self = upsert
    run.registry.delete_self = unavailable
    with pytest.raises(DaemonRequestError):
        run.lifecycle.discover()
    assert OTHER_ID in run.members

    run.registry.delete_self = run.members.discard
    run.lifecycle.discover()
    assert run.members == {ORG_ID}


@pytest.mark.parametrize("departed", ["before the write", "during the write"])
def test_a_later_join_keeps_its_row_while_the_old_one_is_taken_back(monkeypatch, departed):
    run = _Pass(monkeypatch)
    if departed == "before the write":
        run.during(run.lifecycle.admission, "claim_and_create_default_org", run.leave)
    else:
        leaving = [run.leave]

        def upsert(org_id):
            if org_id == OTHER_ID and leaving:
                leaving.pop()()
            run.write(org_id)

        run.registry.upsert_self = upsert
    lock = run.lifecycle._own_row = WatchedRowLock()
    joining = Thread(target=run.lifecycle.changed, args=("join", {"spaceId": OTHER_ID}))
    waited = []

    def delete(org_id):
        run.left.clear()
        joining.start()
        waited.append(lock.awaited.wait(5))
        run.members.discard(org_id)

    run.registry.delete_self = delete
    run.lifecycle.discover()
    joining.join(10)
    assert waited == [True]
    assert run.written.count(OTHER_ID) == (1 if departed == "before the write" else 2)
    assert run.members == {ORG_ID, OTHER_ID}
