"""An operator's one-time, host-proved choice is tied to a member incarnation."""

from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from threading import Barrier

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mobe.core.runtime.harness.external import HostRoute, PROTOCOL, REQUIRED


@pytest.fixture
def subject():
    from mobe.core.app.application.actors.communications import Subject

    return Subject("issuer", "uid", "owner", "device", "agent:id", "creation", "entry")


def proposal(**changes):
    return {
        "protocol": PROTOCOL, "capabilities": sorted(REQUIRED),
        "host": "installation", "subject": "member", "context": "route",
        "authorization": "grant-1", "execution": "resume-1", **changes,
    }


@pytest.fixture
def local(tmp_path, subject):
    from mobe.core.app.application.actors.communications import Selections, Offers

    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes_raw()
    now = [20]
    offers = Offers(lambda host: public if host == "installation" else None, clock=lambda: now[0])
    store = Selections(tmp_path)
    return store, offers, key, now


def prepare(local, subject, *, op="first", change=None, source="original", login=4, version=None):
    _, offers, _, _ = local
    return offers.prepare(subject, proposal(**(change or {})), operation=op, version=version,
                          login=login, source=source)


def approve(local, subject, ticket, *, key=None, op="first", login=4, source="original"):
    _, offers, private, _ = local
    signature = (key or private).sign(b64decode(ticket["challenge"]))
    return offers.confirm(ticket["approval"], signature, subject, operation=op, login=login, source=source)


def test_cancel_creates_no_file_and_an_approved_route_survives_a_new_daemon(local, subject, tmp_path):
    store, _, _, _ = local
    assert store.get(subject) is None
    preview = prepare(local, subject)
    claims = json.loads(b64decode(preview["challenge"]))
    assert claims["purpose"] == "confirm" and claims["execution"] == "resume-1"
    assert claims["operation"] == "first"
    assert not list(tmp_path.iterdir())
    intent = approve(local, subject, preview)
    assert not list(tmp_path.iterdir())
    assert intent.proposed.route == HostRoute("installation", "member", "route", "grant-1")
    stage = store.begin(intent)
    assert stage.phase == "stopping"
    assert store.authorized(subject, stage.version) is None
    assert store.begin(intent) == stage
    assert store.lookup(subject, "first") == stage
    active = store.commit(stage)
    assert active.phase == "external"
    assert type(store)(tmp_path).authorized(subject, stage.version) == intent.proposed
    assert store.authorized(subject, "stale") is None
    assert store.begin(intent) == active
    assert store.get(subject) == active
    with pytest.raises(PermissionError):
        approve(local, subject, preview)


@pytest.mark.parametrize("field", ("issuer", "uid", "owner", "device", "agent", "entity", "member"))
def test_replacement_cannot_confirm_read_or_resume(local, subject, field):
    other = replace(subject, **{field: "new"})
    with pytest.raises(PermissionError):
        approve(local, other, prepare(local, subject))
    store = local[0]
    active = store.commit(store.begin(approve(local, subject, prepare(local, subject))))
    assert store.get(other) is None and store.lookup(other, "first") is None
    assert store.authorized(other, active.version) is None


@pytest.mark.parametrize("reason", ("late", "before", "signer", "source", "login", "op", "daemon", "registry"))
def test_invalid_confirmations_are_consumed(local, subject, reason):
    _, offers, _, now = local
    ticket = prepare(local, subject)
    params = {}
    if reason in {"late", "before"}:
        now[0] += 120 if reason == "late" else -1
    elif reason == "signer":
        params["key"] = Ed25519PrivateKey.generate()
    elif reason in {"op", "login", "source"}:
        params[reason] = 9 if reason == "login" else "other"
    elif reason == "daemon":
        local = local[0], type(offers)(offers.resolve), local[2], now
    else:
        offers.resolve = lambda _: None
    with pytest.raises(PermissionError):
        approve(local, subject, ticket, **params)
    assert not local[0].get(subject)
    now[0] = 20
    with pytest.raises(PermissionError):
        approve(local, subject, ticket)


@pytest.mark.parametrize("changes", (
    {"host": "unverified"}, {"protocol": "earlier"}, {"execution": ""},
    {"capabilities": ["call"]}, {"capabilities": "accept"},
    {"publicKey": "self-provided"}, {"onBehalfOf": "user"}, {"sessionRef": "copy"},
    {"args": ["--model"]}, {"context": "control\ncharacters"},
))
def test_host_cannot_define_its_own_authority(local, subject, changes):
    with pytest.raises(PermissionError):
        prepare(local, subject, change=changes)


def test_production_admits_no_unverified_installations(subject):
    from mobe.core.app.application.actors.communications import Offers

    with pytest.raises(PermissionError):
        prepare((None, Offers(), None, None), subject)


def test_two_confirmations_compete_once_even_across_managers(local, subject):
    store = local[0]
    barrier = Barrier(2)

    def attempt(op):
        intent = approve(local, subject, prepare(local, subject, op=op), op=op)
        other = type(store)(store.path.parent)
        barrier.wait(3)
        try:
            return other.begin(intent)
        except PermissionError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ("one", "two")))
    winner, = [r for r in results if r]
    assert winner == store.get(subject)
    assert store.authorized(subject, winner.version) is None
    assert store.commit(winner).phase == "external"


def test_pause_cannot_overtake_a_reservation_or_frame_write_for_one_member(local, subject):
    from mobe.core.app.application.actors.communications import DispatchBusy, dispatch_window

    store, _, _, _ = local
    intent = approve(local, subject, prepare(local, subject))
    other = replace(subject, agent="agent:peer", member="peer")
    theirs = approve(local, other, prepare(local, other))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with dispatch_window(subject.agent, subject.member, delivery_id="first"):
            with pytest.raises(DispatchBusy):
                pool.submit(store.begin, intent).result(timeout=5)
            assert store.get(subject) is None
            assert pool.submit(store.begin, theirs).result(timeout=5).phase == "stopping"
        with dispatch_window(subject.agent, subject.member, delivery_id=None):
            with pytest.raises(DispatchBusy), dispatch_window(subject.agent, subject.member, delivery_id="new"):
                pytest.fail("A pause excludes all deliveries")
        assert pool.submit(store.begin, intent).result(timeout=5).phase == "stopping"


def test_no_old_authority_during_replacement_or_after_revocation(local, subject):
    store = local[0]
    initial = approve(local, subject, prepare(local, subject))
    old = store.commit(store.begin(initial))
    stale_request = prepare(local, subject, op="another")
    with pytest.raises(PermissionError):
        store.begin(approve(local, subject, stale_request, op="another"))
    replacement = prepare(local, subject, op="new", version=old.version, change={"authorization": "grant-2"})
    next_stage = store.begin(approve(local, subject, replacement, op="new"))
    assert not store.authorized(subject, old.version)
    assert not store.authorized(subject, next_stage.version)
    with pytest.raises(PermissionError):
        store.commit(replace(old, phase="stopping"))
    assert store.lookup(subject, "first") == old
    active = store.commit(next_stage)
    assert store.authorized(subject, active.version).route.authorization == "grant-2"
    with pytest.raises(PermissionError):
        store.withdraw(subject, "revoke", old.version)
    revoked = store.commit(store.withdraw(subject, "revoke", active.version))
    assert revoked.phase == "revoked" and revoked.version != active.version
    assert not store.authorized(subject, active.version)
    assert not store.authorized(subject, revoked.version)
    assert store.withdraw(subject, "revoke", active.version) == revoked
    assert store.begin(initial) == old
    assert store.get(subject) == revoked


def test_late_installation_failure_cannot_reject_another_choice_or_a_completed_launch(local, subject):
    store = local[0]
    first = store.commit(store.begin(approve(local, subject, prepare(local, subject))))
    replacement = prepare(local, subject, op="new", version=first.version, change={"authorization": "grant-2"})
    active = store.commit(store.begin(approve(local, subject, replacement, op="new")))
    store.reject_launch(subject, first.version)
    assert store.lookup(subject, "first") == first
    assert store.get(subject) == active
    store.mark_launch(active, started=True)
    store.reject_launch(subject, active.version)
    assert store.authorized(subject, active.version) == active.intent.proposed


def test_unknown_stop_persists_without_resuming_or_activating_a_second_member(local, subject):
    store = local[0]
    intent = approve(local, subject, prepare(local, subject))
    stage = store.begin(intent)
    reloaded = type(store)(store.path.parent)
    assert reloaded.get(subject) == stage
    assert not reloaded.authorized(subject, stage.version)
    with pytest.raises(PermissionError):
        reloaded.withdraw(subject, "another", stage.version)
    with pytest.raises(PermissionError):
        reloaded.begin(replace(intent, proposed=replace(intent.proposed, version="substitution")))
    other = replace(subject, member="separate")
    alternative = approve(local, other, prepare(local, other, change={"subject": "second"}))
    assert reloaded.commit(reloaded.begin(alternative)).phase == "external"
    assert store.get(subject) == stage
