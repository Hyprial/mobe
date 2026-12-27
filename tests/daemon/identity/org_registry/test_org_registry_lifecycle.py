from threading import Event, Lock, Thread
from types import SimpleNamespace

import pytest

from mobe.core.app.daemon_wiring.onboarding.org_registry import OrgRegistryLifecycle
from mobe.identity import MailboxPrincipal, OrgRegistryRecord, OrgRegistryUnavailable
from mobe.kernel import DaemonRequestError

from .support import UID
from .test_org_registry_discovery import ORG_ID

OTHER_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def record(org_id=ORG_ID, *, default=False, address=None, uid=UID):
    return OrgRegistryRecord(org_id, "personal" if default else "group", uid, 100, address)


def harness(monkeypatch, *, rows=(), local=None, left=(), intent=False, uid=UID):
    from mobe.core.app.daemon_wiring.onboarding import org_registry, org_reregistration

    monkeypatch.setattr(org_reregistration, "owned_organizations", lambda _: {})
    monkeypatch.setattr(org_reregistration, "left_organization_ids", lambda _: set(left))
    monkeypatch.setattr(org_registry, "local_organizations", lambda _, **__: local or {})
    monkeypatch.setattr(org_registry, "left_organization_ids", lambda _: set(left))
    monkeypatch.setattr(org_registry, "default_create_intent", lambda *_: intent)
    monkeypatch.setattr(org_registry, "org_create_intent", lambda *_: None)
    monkeypatch.setattr(org_registry, "committed_org_deletion", lambda *_: None)
    calls = []
    registry = SimpleNamespace(
        list_orgs=lambda: calls.append("list") or rows,
        default_org=lambda **_: None,
        get_org=lambda org_id: next((row for row in rows if row.org_id == org_id), None),
        get_join_address=lambda _: None,
        set_join_address=lambda org_id, locator: calls.append(("locator", org_id, locator)),
        upsert_self=lambda org_id: calls.append(("upsert", org_id)),
        delete_self=lambda org_id: calls.append(("delete", org_id)),
        remove_member=lambda org_id, uid: calls.append(("remove", org_id, uid)),
    )
    principal = MailboxPrincipal("https://issuer.example.invalid", uid, "mutable-display-name", 1)
    logs = []

    def log(level, component, event, **fields):
        logs.append((level, component, event, fields))

    runtime = SimpleNamespace(facade=SimpleNamespace(has_refused_space=lambda *_: False, space_meta=lambda _: {}))
    admission = SimpleNamespace(
        app=SimpleNamespace(
            mobe_home=None, owner=principal.owner, user_issuer=principal.issuer,
            network_isolated=False, _start_forwarding_supervisor=lambda: None,
            _require_orgfs_runtime=lambda: runtime,
            stop_event=Event(),
            _log=log,
            logs=logs,
        ),
        org_registry_claim=lambda: registry, principal=lambda: principal,
        claim_and_create_default_org=lambda org, *, registry_claim, **kwargs: calls.append(("create", org, kwargs))
        or SimpleNamespace(org_id=ORG_ID, created={"org": f"group-{ORG_ID}", "spaceId": ORG_ID}, winning_org=record(default=True, uid=uid)),
        request=lambda address, **_: calls.append(("request", address)) or {"spaceId": ORG_ID},
        address=lambda _: {"address": "verified-address"},
        locator=lambda _: "verified-address",
        set_policy=lambda *args, **kwargs: calls.append(("policy", *args)),
    )
    return OrgRegistryLifecycle(admission), registry, calls


def wire_requester(lifecycle, principal, outcomes, monkeypatch):
    from mobe.core.app.daemon_wiring.onboarding import org_mailbox

    app = lifecycle.app
    app._forwarding_supervisor = SimpleNamespace(
        derive_client_key=lambda *_args, **_kwargs: "nodekey:" + "22" * 32,
        mailbox_open=lambda **_kwargs: {},
    )
    admission = org_mailbox.OrgRequestAdmission(app, lambda *_args: object(), None)
    admission.principal = principal
    admission.org_registry_claim = lifecycle.admission.org_registry_claim
    lifecycle.admission = admission
    attempts = []

    class Requester:
        def __init__(self, *, principal, **_kwargs):
            self.principal = principal

        def request(self, _address):
            attempts.append(self.principal())
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    monkeypatch.setattr(org_mailbox, "MailboxRequester", Requester)
    return admission, attempts


def test_fresh_device_uses_verified_default_locator(monkeypatch):
    lifecycle, _, calls = harness(monkeypatch, rows=[record(default=True, address="verified-address")])
    lifecycle.discover()
    assert calls == ["list", ("request", "verified-address")]


def test_login_join_pending_retries_the_same_request_and_logs_each_outcome(monkeypatch):
    lifecycle, _, calls = harness(monkeypatch, rows=[record(default=True, address="verified-address")])
    outcomes = iter([
        DaemonRequestError(
            "REQUEST_PENDING",
            "controlled pending",
            {"requestId": "request-0001", "retryAfterMs": 1},
        ),
        {"spaceId": ORG_ID},
    ])

    def request(address, **_):
        calls.append(("request", address))
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    lifecycle.admission.request = request
    serving = []
    lifecycle.discover(before_join=lambda: serving.append(True))

    assert serving == [True]
    assert calls == ["list", ("request", "verified-address"), ("request", "verified-address")]
    assert lifecycle.app.logs == [
        (
            "info",
            "org",
            "org.request.pending",
            {"orgId": ORG_ID, "requestId": "request-0001", "retryAfterMs": 1},
        ),
        ("info", "org", "org.request.joined", {"orgId": ORG_ID}),
    ]


def test_login_join_failure_is_logged_without_turning_login_into_a_failure(monkeypatch):
    lifecycle, _, _ = harness(monkeypatch, rows=[record(default=True, address="verified-address")])
    lifecycle.admission.request = lambda *_args, **_kwargs: (_ for _ in ()).throw(
        DaemonRequestError(
            "ORG_REGISTRY_UNAVAILABLE",
            "controlled post-join registry failure",
            {"registryReason": "server-error", "registryHttpStatus": 500},
        )
    )
    lifecycle.app.stop_event.wait = lambda _timeout=None: True
    serving = []

    lifecycle.discover(before_join=lambda: serving.append(True))

    assert serving == [True]
    assert lifecycle.app.logs == [
        (
            "warn",
            "org",
            "org.request.failed",
            {
                "orgId": ORG_ID,
                "code": "ORG_REGISTRY_UNAVAILABLE",
                "registryReason": "server-error",
                "registryHttpStatus": 500,
            },
        )
    ]


def test_pending_login_join_stops_with_the_daemon_and_stays_pending(monkeypatch):
    lifecycle, _, calls = harness(monkeypatch, rows=[record(default=True, address="verified-address")])

    def pending(*args, **kwargs):
        lifecycle.app.stop_event.set()
        raise DaemonRequestError(
            "REQUEST_PENDING",
            "controlled pending",
            {"requestId": "request-0001", "retryAfterMs": 60_000},
        )

    lifecycle.admission.request = pending
    serving = []

    lifecycle.discover(before_join=lambda: serving.append(True))

    assert serving == [True]
    assert calls == ["list"]
    assert lifecycle.app.logs == [
        (
            "info",
            "org",
            "org.request.pending",
            {"orgId": ORG_ID, "requestId": "request-0001", "retryAfterMs": 60_000},
        )
    ]


def test_identity_conflict_before_login_join_keeps_its_own_failure(monkeypatch):
    lifecycle, _, _ = harness(monkeypatch, rows=[record(default=True, address="verified-address")])
    principal = lifecycle.admission.principal()
    changed = MailboxPrincipal(principal.issuer, principal.uid, principal.owner, principal.generation + 1)
    principals = iter([principal, principal, changed])
    lifecycle.admission.principal = lambda: next(principals)
    serving = []

    with pytest.raises(DaemonRequestError) as raised:
        lifecycle.discover(before_join=lambda: serving.append(True))

    assert raised.value.code == "IDENTITY_CONFLICT"
    assert serving == []
    assert lifecycle.app.logs == []


def test_generation_change_during_pending_wait_rejects_before_another_send(monkeypatch):
    lifecycle, _, _ = harness(monkeypatch, rows=[record(default=True, address="verified-address")])
    original = lifecycle.admission.principal()
    generation = [1]

    def current():
        return MailboxPrincipal(original.issuer, original.uid, original.owner, generation[0])

    outcomes = [
        DaemonRequestError(
            "REQUEST_PENDING",
            "controlled pending",
            {"requestId": "request-0001", "retryAfterMs": 1},
        ),
        {"spaceId": ORG_ID},
    ]
    _, attempts = wire_requester(lifecycle, current, outcomes, monkeypatch)
    serving = []

    real_request = lifecycle.admission.request

    def request_with_generation_change(address, **kwargs):
        if len(attempts) == 1:
            generation[0] = 2
        return real_request(address, **kwargs)

    lifecycle.admission.request = request_with_generation_change
    lifecycle.discover(before_join=lambda: serving.append(True))

    assert serving == [True]
    assert attempts == [(original.issuer, original.uid, original.owner, 1)]
    assert lifecycle.app.logs[-1] == (
        "warn",
        "org",
        "org.request.failed",
        {"orgId": ORG_ID, "code": "IDENTITY_CONFLICT"},
    )


def test_daemon_stop_rejects_org_request_before_any_send(monkeypatch):
    lifecycle, _, _ = harness(monkeypatch)
    principal = lifecycle.admission.principal()
    admission, attempts = wire_requester(
        lifecycle,
        lambda: principal,
        [{"spaceId": ORG_ID}],
        monkeypatch,
    )
    lifecycle.app.stop_event.set()

    with pytest.raises(DaemonRequestError) as raised:
        admission.request("controlled-address", deadline_seconds=30)

    assert raised.value.code == "SERVICE_UNAVAILABLE"
    assert attempts == []


def test_claim_loser_publishes_serving_before_a_blocked_locator_read(monkeypatch):
    lifecycle, registry, calls = harness(monkeypatch)
    lifecycle.admission.claim_and_create_default_org = lambda _, *, registry_claim: SimpleNamespace(
        org_id=ORG_ID, created=None, winning_org=record(default=True),
    )
    locator_started = Event()
    finish_locator = Event()

    def default_org(**_kwargs):
        locator_started.set()
        assert finish_locator.wait(timeout=5.0)
        return record(default=True, address="winner-locator")

    registry.default_org = default_org
    serving = Event()
    serving_calls = []

    def before_join():
        serving_calls.append(True)
        serving.set()

    worker = Thread(target=lambda: lifecycle.discover(before_join=before_join))
    worker.start()
    try:
        assert locator_started.wait(timeout=1.0)
        assert serving.wait(timeout=0.25)
        assert worker.is_alive()
    finally:
        finish_locator.set()
        worker.join(timeout=2.0)
    assert not worker.is_alive()
    assert serving_calls == [True]
    assert calls == ["list", ("request", "winner-locator")]
    assert lifecycle.app.logs == [("info", "org", "org.request.joined", {"orgId": ORG_ID})]


def test_claim_loser_locator_failure_is_scoped_and_other_groups_proceed(monkeypatch):
    lifecycle, registry, calls = harness(
        monkeypatch,
        rows=[record(OTHER_ID, address="group-address")],
    )
    lifecycle.admission.claim_and_create_default_org = lambda _, *, registry_claim: SimpleNamespace(
        org_id=ORG_ID, created=None, winning_org=record(default=True),
    )
    registry.default_org = lambda **_kwargs: (_ for _ in ()).throw(
        OrgRegistryUnavailable("server-error")
    )
    lifecycle.admission.request = lambda address, **_kwargs: calls.append(("request", address)) or {
        "spaceId": OTHER_ID if address == "group-address" else ORG_ID,
    }
    serving = []

    lifecycle.discover(before_join=lambda: serving.append(True))

    assert serving == [True, True]
    assert calls == ["list", ("request", "group-address")]
    assert lifecycle.app.logs == [
        (
            "warn",
            "org",
            "org.request.failed",
            {
                "orgId": ORG_ID,
                "code": "ORG_REGISTRY_UNAVAILABLE",
                "registryReason": "server-error",
            },
        ),
        ("info", "org", "org.request.joined", {"orgId": OTHER_ID}),
    ]


def test_initial_claim_failure_remains_a_login_failure(monkeypatch):
    lifecycle, _, _ = harness(monkeypatch)
    lifecycle.admission.claim_and_create_default_org = lambda _, *, registry_claim: (_ for _ in ()).throw(
        OrgRegistryUnavailable("server-error")
    )
    serving = []

    with pytest.raises(DaemonRequestError) as raised:
        lifecycle.discover(before_join=lambda: serving.append(True))

    assert raised.value.code == "ORG_REGISTRY_UNAVAILABLE"
    assert serving == []
    assert lifecycle.app.logs == []


def test_pending_default_does_not_starve_another_discovered_join(monkeypatch):
    lifecycle, _, calls = harness(
        monkeypatch,
        rows=[
            record(default=True, address="default-address"),
            record(OTHER_ID, address="group-address"),
        ],
    )
    default_attempts = [0]

    def request(address, **_kwargs):
        calls.append(("request", address))
        if address == "group-address":
            return {"spaceId": OTHER_ID}
        default_attempts[0] += 1
        if default_attempts[0] == 1:
            raise DaemonRequestError(
                "REQUEST_PENDING",
                "controlled pending",
                {"requestId": "default-request", "retryAfterMs": 1},
            )
        return {"spaceId": ORG_ID}

    lifecycle.admission.request = request
    serving = []
    lifecycle.discover(before_join=lambda: serving.append(True))

    assert serving == [True, True]
    assert calls == [
        "list",
        ("request", "default-address"),
        ("request", "group-address"),
        ("request", "default-address"),
    ]
    assert lifecycle.app.logs == [
        (
            "info",
            "org",
            "org.request.pending",
            {"orgId": ORG_ID, "requestId": "default-request", "retryAfterMs": 1},
        ),
        ("info", "org", "org.request.joined", {"orgId": OTHER_ID}),
        ("info", "org", "org.request.joined", {"orgId": ORG_ID}),
    ]


def test_retained_default_without_locator_is_a_join_failure_after_serving(monkeypatch):
    lifecycle, _, _ = harness(monkeypatch, rows=[record(default=True)])
    serving = []

    lifecycle.discover(before_join=lambda: serving.append(True))

    assert serving == [True]
    assert lifecycle.app.logs == [
        (
            "warn",
            "org",
            "org.request.failed",
            {"orgId": ORG_ID, "code": "ORG_REQUESTS_CLOSED"},
        )
    ]


def test_absent_replica_and_locator_prove_no_membership(monkeypatch):
    lifecycle, _, calls = harness(monkeypatch, rows=[record(default=True)])
    with pytest.raises(DaemonRequestError):
        lifecycle.discover()
    assert calls == ["list"]


def test_committed_default_uses_exact_uuid_after_rename(monkeypatch):
    local = {ORG_ID: SimpleNamespace(name="group-renamed", seat="active", attached=True)}
    lifecycle, _, calls = harness(monkeypatch, rows=[record(default=True)], local=local)
    lifecycle.discover()
    assert ("create", "我的个人组织", {"verified_default_org_id": ORG_ID}) in calls
    assert ("upsert", ORG_ID) in calls


def test_join_upserts_unpublished_exact_uuid_even_before_discovery(monkeypatch):
    lifecycle, _, calls = harness(monkeypatch)
    lifecycle.changed("join", {"spaceId": ORG_ID})
    assert calls == [("upsert", ORG_ID)]


def test_leave_and_remove_filter_uncommitted_device_and_agent_actions(monkeypatch):
    lifecycle, _, calls = harness(monkeypatch, rows=[record()], left=[ORG_ID])
    result = {"phase": "complete", "spaceId": ORG_ID}
    lifecycle.changed("remove", {**result, "membershipAction": "preserved"}, target=(ORG_ID, UID))
    lifecycle.changed("remove", result, target=None)
    lifecycle.changed("remove", result, target=(OTHER_ID, UID))
    lifecycle.changed("remove", result, target=(ORG_ID, UID))
    lifecycle.changed("leave", {**result, "phase": "orgfs-pending"})
    lifecycle.changed("leave", result)
    assert calls == [("remove", ORG_ID, UID), ("delete", ORG_ID)]


def test_a_join_notice_that_comes_after_the_leave_does_not_restore_the_row(monkeypatch):
    lifecycle, _, calls = harness(monkeypatch, left=[ORG_ID])
    lifecycle.changed("leave", {"phase": "complete", "spaceId": ORG_ID})
    lifecycle.changed("join", {"spaceId": ORG_ID})
    assert calls == [("delete", ORG_ID)]


def test_an_old_leave_notice_does_not_remove_the_row_of_a_later_join(monkeypatch):
    left = [ORG_ID]
    lifecycle, _, calls = harness(monkeypatch, left=left)
    left.clear()
    lifecycle.changed("join", {"spaceId": ORG_ID})
    lifecycle.changed("leave", {"phase": "complete", "spaceId": ORG_ID})
    assert calls == [("upsert", ORG_ID)]


class WatchedRowLock:
    """Tells when a notice finds the lock taken and has to wait for it."""

    def __init__(self):
        self._lock = Lock()
        self.awaited = Event()

    def __enter__(self):
        if not self._lock.acquire(blocking=False):
            self.awaited.set()
            assert self._lock.acquire(timeout=20)

    def __exit__(self, *_error):
        self._lock.release()


def test_a_leave_notice_waits_for_the_join_notice_that_is_being_written(monkeypatch):
    left = []
    lifecycle, registry, calls = harness(monkeypatch, left=left)
    entered, release = Event(), Event()

    def upsert(org_id):
        entered.set()
        assert release.wait(10)
        calls.append(("upsert", org_id))

    registry.upsert_self = upsert
    lock = lifecycle._own_row = WatchedRowLock()
    joining = Thread(target=lifecycle.changed, args=("join", {"spaceId": ORG_ID}))
    leaving = Thread(
        target=lifecycle.changed, args=("leave", {"phase": "complete", "spaceId": ORG_ID})
    )
    joining.start()
    try:
        assert entered.wait(10)
        left.append(ORG_ID)
        leaving.start()
        assert lock.awaited.wait(10)
        assert leaving.is_alive() and calls == []
    finally:
        release.set()
    joining.join(10)
    leaving.join(10)
    assert calls == [("upsert", ORG_ID), ("delete", ORG_ID)]


def test_discovery_reports_outage_before_touching_local_state(monkeypatch):
    lifecycle, registry, calls = harness(monkeypatch)

    def unavailable():
        raise OrgRegistryUnavailable("server-error")

    registry.list_orgs = unavailable
    with pytest.raises(DaemonRequestError, match="organization registry"):
        lifecycle.discover()
    assert calls == []


@pytest.mark.parametrize("outage", [None, "missing-row", "ordinary-join", "login"])
def test_join_commits_before_index_and_preserves_state_on_failure(monkeypatch, outage):
    from contextlib import contextmanager

    from mobe.core.domain.cells.kinds.org.network import ipc
    from mobe.core.domain.cells.kinds.org.network.request.operations import join_approved_request

    rows = [record(default=True, address="verified-address")] if outage == "login" else []
    lifecycle, registry, calls = harness(monkeypatch, rows=rows)
    settled = {"org": "group-renamed", "spaceId": ORG_ID, "steps": [{"kind": "join-org", "ok": True}]}
    committed = set()
    app = lifecycle.app
    app.org_request_admission = SimpleNamespace(registry_lifecycle=lifecycle)
    app._request_forwarding_reconcile = lambda *_args, **_kwargs: calls.append("reconcile")

    class Actors:
        in_turn = False

        @contextmanager
        def use_org(self, org):
            assert org == "group-renamed"
            self.in_turn = True
            try:
                yield SimpleNamespace(org_join=commit)
            finally:
                self.in_turn = False

        def prune_if_unowned(self, _org):
            pass

    actors = Actors()

    def commit(_link):
        assert actors.in_turn
        committed.add(ORG_ID)
        calls.append("commit")
        return settled

    def upsert(org_id):
        assert not actors.in_turn
        assert org_id in committed
        calls.append(("upsert", org_id))
        if outage == "missing-row":
            raise OrgRegistryUnavailable("organization-not-registered", remote_error="org_not_found")
        if outage in {"ordinary-join", "login"}:
            raise OrgRegistryUnavailable("server-error")

    registry.upsert_self = upsert
    monkeypatch.setattr(ipc, "_org_from_link", lambda _: "group-renamed")
    monkeypatch.setattr(ipc, "_org_actors", lambda _: actors)
    if outage == "login":
        lifecycle.admission.request = lambda *_args, **_kwargs: join_approved_request(app, "approved-test-invite")
        with pytest.raises(DaemonRequestError) as raised:
            lifecycle.discover()
        assert raised.value.code == "ORG_REGISTRY_UNAVAILABLE"
    elif outage == "ordinary-join":
        with pytest.raises(DaemonRequestError, match="server-error") as raised:
            ipc.ipc_org_join(app, {"link": "ordinary-test-invite"})
        assert raised.value.code == "DAEMON_ERROR"
        assert raised.value.data is None
    else:
        assert ipc.ipc_org_join(app, {"link": "ordinary-test-invite"}) == settled
    assert committed == {ORG_ID}
    assert calls == (["list"] if outage == "login" else []) + ["commit", "reconcile", ("upsert", ORG_ID)]


def test_login_repairs_only_known_positive_seats_and_tombstones(monkeypatch):
    from mobe.core.app.daemon_wiring.onboarding import org_registry

    default_id = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
    tombstone_id = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
    unregistered_id = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    local = {
        ORG_ID: SimpleNamespace(name="group-present", seat="active", attached=True),
        tombstone_id: SimpleNamespace(name="group-departed", seat="removed", attached=False),
        unregistered_id: SimpleNamespace(name="group-old", seat="active", attached=True),
    }
    lifecycle, _, calls = harness(
        monkeypatch,
        rows=[record(default_id, default=True), record(), record(tombstone_id), record(OTHER_ID)],
        local=local, left=[default_id],
    )
    monkeypatch.setattr(org_registry, "left_organization_ids", lambda _: {default_id})
    lifecycle.discover()
    assert calls == ["list", ("upsert", ORG_ID), ("delete", tombstone_id)]


def test_concurrent_loser_waits_for_exact_winner_locator(monkeypatch):
    from threading import Event

    lifecycle, registry, calls = harness(monkeypatch)
    lifecycle.app.stop_event = Event()
    lifecycle.admission.claim_and_create_default_org = lambda _, *, registry_claim: SimpleNamespace(
        org_id=ORG_ID, created=None, winning_org=record(default=True),
    )
    responses = iter([record(default=True), record(default=True, address="winner-locator")])
    registry.default_org = lambda **_: next(responses)
    lifecycle.discover()
    assert calls == ["list", ("request", "winner-locator")]


def test_join_result_must_confirm_discovered_uuid(monkeypatch):
    lifecycle, _, calls = harness(monkeypatch, rows=[record(default=True, address="verified-address")])
    lifecycle.admission.request = lambda *_args, **_kwargs: {"spaceId": OTHER_ID}
    with pytest.raises(DaemonRequestError, match="organization registry"):
        lifecycle.discover()
    assert calls == ["list"]


def test_discovery_starts_the_cold_forwarding_supervisor_before_request(monkeypatch):
    lifecycle, _, calls = harness(monkeypatch, rows=[record(default=True, address="verified-address")])
    lifecycle.app._start_forwarding_supervisor = lambda: calls.append("start-forwarding")
    lifecycle.discover()
    assert calls == ["list", "start-forwarding", ("request", "verified-address")]


def test_default_name_does_not_use_tombstoned_machine_keys(monkeypatch):
    from mobe.core.app.daemon_wiring.onboarding import org_registry

    lifecycle, _, calls = harness(monkeypatch)
    monkeypatch.setattr(
        org_registry,
        "committed_org_deletion",
        lambda *_: (_ for _ in ()).throw(AssertionError("display naming must not read tombstones")),
    )
    lifecycle.discover()
    assert ("create", "我的个人组织", {}) in calls


def test_verified_default_resumes_matching_uuid_intent_with_original_name(monkeypatch):
    from mobe.core.app.daemon_wiring.onboarding import org_registry

    lifecycle, _, calls = harness(monkeypatch, rows=[record(default=True)])
    org_key = f"group-{ORG_ID}"
    monkeypatch.setattr(
        org_registry,
        "default_create_intent",
        lambda _, candidate, org_id: (candidate, org_id) == (org_key, ORG_ID),
    )
    monkeypatch.setattr(
        org_registry,
        "org_create_intent",
        lambda _, candidate: {"initialName": "最初的个人组织"} if candidate == org_key else None,
    )
    lifecycle.discover()
    assert ("create", "最初的个人组织", {"verified_default_org_id": ORG_ID}) in calls


@pytest.mark.parametrize("replaced", [True, False])
def test_renewing_a_closed_mailbox_publishes_only_a_replacement(monkeypatch, replaced):
    from threading import Lock
    from types import SimpleNamespace

    from mobe.core.app.daemon_wiring.onboarding import org_mailbox
    from mobe.core.domain.cells.kinds.org.network.request import operations

    published, calls = [], []
    admission = object.__new__(org_mailbox.OrgRequestAdmission)
    admission.app = SimpleNamespace(network_isolated=False)
    admission._registry_policy_lock = Lock()
    admission.registry_lifecycle = SimpleNamespace(
        enabled=True, policy_committed=lambda org, space_id, **_: published.append((org, space_id)))

    def ensure(app, org, *, replacing=None):
        calls.append((org, replacing))
        return {"org": org, "accept": False} if replaced else None

    monkeypatch.setattr(org_mailbox, "ipc_org_mailbox_ensure", ensure)
    monkeypatch.setattr(operations, "registry_directory_id", lambda *_: ORG_ID)
    admission.renew("group-team", "mbx-closed")
    assert calls == [("group-team", "mbx-closed")]
    assert published == ([("group-team", ORG_ID)] if replaced else [])


@pytest.mark.parametrize(("registered", "writes"), [(None, 1), ("stale-address", 1), ("current-address", 0)])
def test_publishing_the_address_writes_only_a_difference(monkeypatch, registered, writes):
    from threading import Lock

    from mobe.core.app.daemon_wiring.onboarding import org_mailbox, org_registry
    from mobe.core.domain.cells.kinds.org.network.request import operations

    lifecycle, _, calls = harness(monkeypatch, rows=[record(address=registered)])
    admission = org_mailbox.OrgRequestAdmission(lifecycle.app, lambda *_: object(), None)
    admission.locator = lambda _: "current-address"
    admission.org_registry_claim = lifecycle.admission.org_registry_claim
    admission._registry_policy_lock = Lock()
    admission.registry_lifecycle = org_registry.OrgRegistryLifecycle(admission)
    monkeypatch.setattr(operations, "registry_directory_id", lambda *_: ORG_ID)
    monkeypatch.setattr(org_registry, "registry_directory_id", lambda *_: ORG_ID)
    admission.publish_address("group-team")
    assert calls == [("locator", ORG_ID, "current-address")] * writes


def test_login_policy_reports_registry_outage_after_policy_commit(tmp_path, monkeypatch):
    from functools import partial
    from threading import Lock
    from types import SimpleNamespace

    from mobe.cli.commands.common.support import CliError
    from mobe.cli.commands.login.first_login import _failure
    from mobe.core.app.application.onboarding.first_login.completion import FirstLoginRun
    from mobe.core.app.daemon_wiring.onboarding import org_mailbox, org_registry
    from mobe.core.domain.cells.kinds.org.network.request import operations

    from .support import FakeBetterAuthOrgRegistryServer, make_registry_claim_port, seed_bound_home
    from .test_org_registry_discovery import BASE, row

    lifecycle, _, calls = harness(monkeypatch)
    admission = lifecycle.admission
    admission.registry_lifecycle = lifecycle
    admission._registry_policy_lock = Lock()
    admission.set_policy = partial(org_mailbox.OrgRequestAdmission.set_policy, admission)
    committed = {}

    def commit_policy(app, params):
        assert app is lifecycle.app
        calls.append("policy-commit")
        committed.update(params)
        return params

    monkeypatch.setattr(org_mailbox, "ipc_org_request_policy_set", commit_policy)
    monkeypatch.setattr(operations, "registry_directory_id", lambda *_: ORG_ID)
    monkeypatch.setattr(org_registry, "registry_directory_id", lambda *_: ORG_ID)
    with FakeBetterAuthOrgRegistryServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        admission.org_registry_claim = lambda: registry
        registry = make_registry_claim_port(home, issuer=server.issuer, validate_locator=lambda *_: None)
        server.state.registry_routes[("GET", f"{BASE}/{ORG_ID}")] = (200, {"org": row(creator=UID)})
        server.state.registry_routes[("POST", f"{BASE}/{ORG_ID}/join-address")] = (
            503, {"error": "no such table: synthetic_org"},
        )

        with pytest.raises(DaemonRequestError) as raised:
            lifecycle.discover()
        operation = {"operationId": "synthetic-login", "state": "authenticated"}
        run = FirstLoginRun(operation)
        run.freeze(operation)
        assert raised.value.data == {"registryReason": "server-error", "registryHttpStatus": 503}
        run.stop(raised.value.code, registry_diagnostics=raised.value.data)
        assert committed == {"org": f"group-{ORG_ID}", "accept": True}
        assert calls[-1] == "policy-commit"
        assert "no such table" not in str(raised.value)
        reply = run.answer()["operation"]
        assert reply["state"] == "authenticated"
        assert reply["completion"]["stage"] == "stopped"
        assert reply["completion"]["failure"] == {
            "code": "ORG_REGISTRY_UNAVAILABLE",
            "message": "organization discovery could not complete after sign-in",
            "registryReason": "server-error",
            "registryHttpStatus": 503,
        }
        cli_error = _failure(SimpleNamespace(CliError=CliError), reply["state"], reply["completion"])
        assert cli_error.code == "ORG_REGISTRY_UNAVAILABLE"
        assert cli_error.data["identityCommitted"] is True
        assert cli_error.data["failure"] == reply["completion"]["failure"]
        with pytest.raises(DaemonRequestError) as ordinary:
            admission.set_policy(f"group-{ORG_ID}", True)
        assert ordinary.value.code == "DAEMON_ERROR"
        assert str(ordinary.value) == "organization registry failed (ORG_REGISTRY_UNAVAILABLE: server-error)"
        assert ordinary.value.data is None


def test_public_teardown_registry_error_keeps_existing_fold(monkeypatch):
    from contextlib import nullcontext

    from mobe.core.domain.cells.kinds.org.network import ipc
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    lifecycle, registry, calls = harness(monkeypatch)
    app = lifecycle.app
    app.org_request_admission = SimpleNamespace(registry_lifecycle=lifecycle)
    settled = {"org": "group-test", "spaceId": ORG_ID, "phase": "complete", "orgfsMarked": True}

    def commit(**_kwargs):
        calls.append("delete-commit")
        return settled

    def unavailable(org_id):
        assert org_id == ORG_ID
        calls.append("registry-read")
        raise OrgRegistryUnavailable("server-error")

    registry.get_org = unavailable
    actor = SimpleNamespace(org_delete=commit)
    actors = SimpleNamespace(use_org=lambda _: nullcontext(actor), prune_if_unowned=lambda _: None)
    monkeypatch.setattr(ipc, "_org_actors", lambda _: actors)
    args = {"org": "group-test", "confirmed": True, "operationId": "synthetic-delete"}
    with pytest.raises(DaemonRequestError) as handler:
        ipc.ipc_org_delete(app, args)
    assert handler.value.code == "DAEMON_ERROR"
    assert str(handler.value) == "organization registry failed (ORG_REGISTRY_UNAVAILABLE: server-error)"
    assert handler.value.data is None

    with pytest.raises(DaemonRequestError) as wire:
        METHOD_REGISTRY.invoke(app, "org.delete", args)
    assert wire.value.code == "DAEMON_ERROR"
    assert str(wire.value) == "org.delete handler raised an undeclared error code"
    assert wire.value.data is None
    assert calls == ["delete-commit", "registry-read", "delete-commit", "registry-read"]


def test_first_discovery_uses_the_committed_display_username(monkeypatch):
    from mobe.core.app.daemon_wiring.onboarding import org_registry

    monkeypatch.setattr(org_registry, "read_settings_username", lambda _home: "小星")
    lifecycle, _, calls = harness(monkeypatch)

    lifecycle.discover()

    assert ("create", "小星的个人组织", {}) in calls
    assert all(UID not in str(call) for call in calls if isinstance(call, tuple) and call[0] == "create")


@pytest.mark.parametrize("username", [None, UID, f"u.{UID}", "ou_internal_identifier"])
def test_first_discovery_falls_back_without_exposing_internal_identity(monkeypatch, username):
    from mobe.core.app.daemon_wiring.onboarding import org_registry

    monkeypatch.setattr(org_registry, "read_settings_username", lambda _home: username)
    lifecycle, _, calls = harness(monkeypatch)

    lifecycle.discover()

    assert ("create", "我的个人组织", {}) in calls

@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("phase", ["list", "pre-claim", "claim", "policy", "locator"])
@pytest.mark.parametrize("event", ["shutdown", "relogin", "unchanged"])
def test_recovered_discovery_keeps_the_registry_and_session_of_the_first_login(
    monkeypatch, existing, phase, event,
):
    from mobe.core.app.daemon_wiring.onboarding import org_mailbox, org_registry
    from mobe.core.domain.cells.kinds.org.network.request import operations

    rows = [record(default=True)] if existing else []
    lifecycle, registry, calls = harness(monkeypatch, rows=rows, intent=existing)
    original = current = lifecycle.admission.principal()
    admission, _ = wire_requester(lifecycle, lambda: current, [], monkeypatch)
    chosen = []
    claims = []

    def change(at):
        nonlocal current
        if at == phase:
            if event == "shutdown":
                lifecycle.app.stop_event.set()
            elif event == "relogin":
                current = MailboxPrincipal(original.issuer, original.uid, original.owner, original.generation + 1)

    def choose():
        chosen.append(current)
        return registry

    def claim(app, org, *, registry_claim, verified_default_org_id, **kwargs):
        assert registry_claim is registry
        assert verified_default_org_id == (ORG_ID if existing else None)
        claims.append(current)
        change("claim")
        return SimpleNamespace(
            org_id=ORG_ID,
            created={"org": org, "spaceId": ORG_ID},
            winning_org=record(default=True),
        )

    registry.list_orgs = lambda: change("list") or rows
    admission.org_registry_claim = choose

    def publish(app, params):
        calls.append("policy")
        change("policy")
        return params

    admission.registry_lifecycle = lifecycle
    admission.locator = lambda _: "verified-address"
    registry.get_org = lambda _: change("locator") or record(default=True)
    monkeypatch.setattr(org_mailbox, "ipc_org_request_policy_set", publish)
    monkeypatch.setattr(operations, "registry_directory_id", lambda *_: ORG_ID)
    monkeypatch.setattr(org_registry, "registry_directory_id", lambda *_: ORG_ID)
    lifecycle._default_creation_name = lambda uid: change("pre-claim") or "个人组织"
    monkeypatch.setattr(org_mailbox, "claim_and_create_default_org", claim)
    if event == "unchanged":
        lifecycle.discover(before_join=lambda: None, bound_principal=original)
        assert calls == ["policy", ("locator", ORG_ID, "verified-address"), ("upsert", ORG_ID)]
    else:
        with pytest.raises(DaemonRequestError) as raised:
            lifecycle.discover(before_join=lambda: None, bound_principal=original)
        assert raised.value.code == ("SERVICE_UNAVAILABLE" if event == "shutdown" else "IDENTITY_CONFLICT")
        assert calls == (["policy"] if phase in {"policy", "locator"} else [])
    assert claims == ([original] if event == "unchanged" or phase in {"claim", "policy", "locator"} else [])
    assert chosen == [original]
