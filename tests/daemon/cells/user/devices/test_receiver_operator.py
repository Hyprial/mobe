"""A pinned device selects a real named route from the committed login cell."""

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cell_delivery.approval import local_device_state, owner_pairing
from mobe.core.app.composition.cell_delivery.owner import signed_local_device_event
from mobe.core.app.composition.cell_delivery.receiver.selection import owner_receiver
from mobe.core.app.composition.cells import CellSpaces
from mobe.core.app.onboarding.lifecycle.user_cell import ensure_login_cell
from mobe.core.app.user_key.ipc import signer_for
from mobe.core.domain.cells.interface import open_identity_cache
from mobe.core.domain.cells.kinds.user.interface import HandoffJournal, ReceivingDevice
from mobe.core.domain.cells.ports import CellIdentity
from mobe.core.domain.cells.runtime import CellRuntime
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.identity import DeviceRecord, IdentityTransactionLock, read_identity_snapshot, write_device_record
from mobe.kernel import DaemonRequestError, subject_cell_id
from tests.daemon.cells.user.devices.test_device_operator import Application
from tests.daemon.cells.user.test_login_recovery import commit

PHONE = "d.11111111111141118111111111111111"
LAPTOP = "d.22222222222242228222222222222222"


@pytest.fixture
def devices(tmp_path):
    fs = LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    runtimes = []

    def open_home(device):
        home = tmp_path / device
        app = Application(home, fs)
        fresh = not home.exists()
        if fresh:
            commit(home)
            write_device_record(home, DeviceRecord("test", app.owner, "nodekey:server", "nodekey:client", device_uid=device[2:], name="fixture"))
            with IdentityTransactionLock.acquire(home):
                ensure_login_cell(home, app.state_dir, read_identity_snapshot(home))
        identity = CellIdentity("user:u." + app.user_id, app.user_issuer, "user:alice", True)
        runtime = CellRuntime(fs=fs, spaces=CellSpaces(fs), cache=open_identity_cache(app.state_dir, identity), identity=identity)
        app._cell_runtime = runtime
        runtimes.append(runtime)
        route = SimpleNamespace(name="inbox", type="direct", native_id="isolated-chat", nickname=None)
        gateway = SimpleNamespace(name="work", app_id="isolated-app", routes=(route,))
        app.load_persistent_configuration = lambda: SimpleNamespace(channels=SimpleNamespace(gateways=(gateway,)))
        keys = signer_for(app).store.ensure()
        nomination = {"device": device, "keyId": keys["keyId"], "generation": 1, "state": "active"}
        return app, signed_local_device_event(app, identity, nomination)

    yield open_home
    for runtime in runtimes:
        runtime.close()


def pair(app, *events):
    for event in events:
        local_device_state(app, {"event": event.wire(), "loginGeneration": 1})
    candidate = owner_pairing(app, "propose", {"device": PHONE, "keyId": events[0].key_id, "loginGeneration": 1})
    return owner_pairing(app, "confirm", {**candidate, "loginGeneration": 1})


def command(pairing, **overrides):
    return {"fingerprint": pairing["fingerprint"], "loginGeneration": 1, "expectRevision": 1,
            "adapter": "work", "route": "inbox", **overrides}


def cell(app):
    return app._cell_runtime.lookup(subject_cell_id("user", "u." + app.user_id))


def test_initial_selection_materializes_approved_members_and_survives_restart(devices):
    app, event = devices(PHONE)
    pairing = pair(app, event)
    assert not cell(app).members
    for override in ({"route": "absent"}, {"fingerprint": "f" * 64}, {"expectRevision": 3}, {"loginGeneration": 2}):
        with pytest.raises(DaemonRequestError):
            owner_receiver(app, "select", command(pairing, **override))
    assert cell(app).revision == 1 and not cell(app).members
    expected = {"device": PHONE, "epoch": 1, "adapter": "work", "route": "inbox"}
    assert owner_receiver(app, "select", command(pairing)) == {"selection": expected, "revision": 2}
    assert cell(app).members == (event.member,)
    assert ReceivingDevice.from_cell(cell(app)).document() == expected
    restarted, _ = devices(PHONE)
    assert owner_receiver(restarted, "select", command(pairing))["revision"] == 2
    assert ReceivingDevice.from_cell(cell(restarted)).document() == expected


def test_joined_device_can_vote_but_only_the_pinned_initial_device_can_select(devices):
    initial, first = devices(PHONE)
    joiner, second = devices(LAPTOP)
    pairing = pair(initial, first, second)
    owner_pairing(joiner, "join", {**pairing, "loginGeneration": 1})
    with pytest.raises(DaemonRequestError):
        owner_receiver(initial, "select", command(pairing))
    assert not cell(initial).members
    with pytest.raises(DaemonRequestError):
        owner_receiver(joiner, "select", command(pairing))
    vote = owner_receiver(joiner, "vote", command(pairing))
    assert vote["approval"]["device"] == LAPTOP and vote["selection"]["device"] == PHONE
    selected = owner_receiver(initial, "select", command(pairing, approvals={LAPTOP: vote["approval"]}))
    assert selected["revision"] == 2 and cell(initial).members == (first.member, second.member)
    assert ReceivingDevice.from_cell(cell(joiner)) is None


def test_committed_selection_with_missing_journal_cannot_recreate_authority(devices):
    app, event = devices(PHONE)
    pairing = pair(app, event)
    vote = owner_receiver(app, "vote", command(pairing))
    selected = owner_receiver(app, "select", command(pairing))
    (app.state_dir / "user-receiver.sqlite3").rename(app.state_dir / "saved-receiver.sqlite3")
    restarted, _ = devices(PHONE)
    with pytest.raises(DaemonRequestError):
        owner_receiver(restarted, "select", command(pairing, approvals={PHONE: vote["approval"]}))
    assert ReceivingDevice.from_cell(cell(restarted)).document() == selected["selection"]


def test_interruption_after_cell_commit_resumes_only_from_this_homes_vote(devices, monkeypatch):
    app, event = devices(PHONE)
    pairing = pair(app, event)
    with monkeypatch.context() as scoped:
        def interrupted(*args, **kwargs):
            raise OSError("interrupted between durable cell and receiver installs")
        scoped.setattr(HandoffJournal, "install", interrupted)
        with pytest.raises(DaemonRequestError):
            owner_receiver(app, "select", command(pairing))
    assert cell(app).revision == 2
    restarted, _ = devices(PHONE)
    assert owner_receiver(restarted, "select", command(pairing))["revision"] == 2


def test_earlier_vote_cannot_authorize_a_different_roster_or_stale_local_key(devices):
    from mobe.core.domain.cells.kinds.user.interface import DeviceEvent

    initial, first = devices(PHONE)
    joiner, second = devices(LAPTOP)
    pairing = pair(initial, first, second)
    owner_pairing(joiner, "join", {**pairing, "loginGeneration": 1})
    vote = owner_receiver(joiner, "vote", command(pairing))
    forged = dict(vote["approval"], signature=first.signature)
    with pytest.raises(DaemonRequestError):
        owner_receiver(initial, "select", command(pairing, approvals={LAPTOP: forged}))
    store = signer_for(initial).store.load_for_signing()
    revoke = DeviceEvent.sign(initial._cell_runtime.identity, PHONE, 2, "revoked",
                              store.key_id, store.public_key, store.private_key)
    local_device_state(initial, {"event": revoke.wire(), "loginGeneration": 1})
    with pytest.raises(DaemonRequestError):
        owner_receiver(initial, "select", command(pairing, approvals={LAPTOP: vote["approval"]}))
    assert ReceivingDevice.from_cell(cell(initial)) is None


def test_serving_daemon_delivers_only_after_the_paired_operator_selection(tmp_path, monkeypatch):
    from mobe.core.app.application import DaemonApplication
    from tests.support.user_cell import handoff_peer
    from tests.support.user_cell.serving import bind_local_approvals, isolated_peer

    monkeypatch.setattr(handoff_peer, "CellCache", lambda path: open_identity_cache(path.parent, handoff_peer.IDENTITY))
    with isolated_peer(tmp_path, monkeypatch) as peer:
        bind_local_approvals(peer)
        app = peer.app
        origin = owner_pairing(app, "propose", {"device": peer.device, "keyId": peer.event.key_id, "loginGeneration": 1})
        DaemonApplication._start_owner_device_endpoint(app, peer.net, peer.keys)
        try:
            request = peer.request("operator-selected")
            assert DaemonApplication._submit_owner_device_copy(app, request) is None
            assert app._owner_device_endpoint.listener is None
            selected = DaemonApplication.owner_device_receiver(app, "select", command(origin))
            committed = ReceivingDevice.from_cell(peer.runtime.lookup(peer.service.cell_id))
            assert selected["selection"] == committed.document()
            assert app._owner_device_endpoint.listener is not None
            delivered = DaemonApplication._submit_owner_device_copy(app, request)
            assert delivered.accepted and delivered.native_message_id == "posted-1"
            assert DaemonApplication._original_owner_device_copy(app, request).native_message_id == "posted-1"
            assert peer.gateway.count() == 1
        finally:
            app._owner_device_endpoint.close()


@pytest.mark.parametrize("epoch", (1, 2))
def test_joined_home_with_unproven_old_epoch_keeps_receipts_and_refuses_new_posts(devices, epoch):
    from mobe.core.app.composition.cell_delivery.approval import verified_local_registry
    from mobe.core.app.composition.cell_delivery.owner import compose_owner_receiver

    initial, first = devices(PHONE)
    joiner, second = devices(LAPTOP)
    pairing = pair(initial, first, second)
    owner_pairing(joiner, "join", {**pairing, "loginGeneration": 1})
    joiner._bound_inbox_uid = lambda: "u." + joiner.user_id
    service = compose_owner_receiver(joiner, lambda: verified_local_registry(joiner, 1))
    old = ReceivingDevice(LAPTOP, epoch, "work", "inbox")
    base = cell(joiner)
    joiner._cell_runtime.update(base.cell_id, members=(first.member, second.member),
                                params={**base.params, "user.delivery": old.document()}, expect_revision=1)
    service.journal.install(old.document(), [], local_key_id=second.key_id)
    service.journal.admit(old.document(), "saved", "digest", local_key_id=second.key_id)
    service.journal.settle("saved", "digest", {"effect": "existing"})
    assert service.local_copy_permit(base.authority) is None
    assert service.original_local_copy(base.authority, old.document(), "saved", "digest") == {"effect": "existing"}
    assert cell(joiner).params["user.delivery"] == old.document()


def test_paired_handoff_verifies_destination_key_and_persists_origin_across_restart(devices):
    from mobe.core.app.composition.cell_delivery.approval import verified_local_registry
    from mobe.core.app.composition.cell_delivery.owner import compose_owner_receiver
    from mobe.core.runtime.ports.interface import HandoffError
    from mobe.core.edge.adapters.storage.user_delivery.interface import SqliteDeliveryRows

    initial, first = devices(PHONE)
    joiner, second = devices(LAPTOP)
    pairing = pair(initial, first, second)
    owner_pairing(joiner, "join", {**pairing, "loginGeneration": 1})
    ballot = owner_receiver(joiner, "vote", command(pairing))
    owner_receiver(initial, "select", command(pairing, approvals={LAPTOP: ballot["approval"]}))
    base = cell(initial)
    cache = open_identity_cache(joiner.state_dir, joiner._cell_runtime.identity)
    try:
        cache.put(base, dirty=False)
    finally:
        cache.close()
    joiner, _ = devices(LAPTOP)
    initial._bound_inbox_uid = lambda: "u." + initial.user_id
    joiner._bound_inbox_uid = lambda: "u." + joiner.user_id
    source = compose_owner_receiver(initial, lambda: verified_local_registry(initial, 1))
    target = compose_owner_receiver(joiner, lambda: verified_local_registry(joiner, 1))
    next_device = ReceivingDevice(LAPTOP, 2, "work", "inbox")
    ready = target.offer(next_device, expect_revision=base.revision)
    transfer = source.release(next_device, ready, expect_revision=base.revision)
    evidence = transfer["handoff"]
    assert evidence["origin"]["fingerprint"] == pairing["fingerprint"]
    assert evidence["origin"]["successorKeyId"] == second.key_id
    assert source.local_copy_permit(base.authority) is None
    for altered in ({"fingerprint": "a" * 64}, {"successorKeyId": first.key_id}):
        invalid = dict(transfer, handoff={**evidence, "origin": {**evidence["origin"], **altered}})
        with pytest.raises(HandoffError):
            target.accept(invalid)
    legacy = dict(transfer, handoff={k: v for k, v in evidence.items() if k != "origin"})
    with pytest.raises(HandoffError):
        target.accept(legacy)
    target.accept(transfer)
    assert target.local_copy_permit(base.authority).selection == next_device
    installed, _ = devices(LAPTOP)
    installed._bound_inbox_uid = lambda: "u." + installed.user_id
    reopened = compose_owner_receiver(installed, lambda: verified_local_registry(installed, 1))
    assert reopened.local_copy_permit(base.authority).selection == next_device
    assert reopened.accept(legacy).params["user.delivery"] == next_device.document()
    assert reopened.journal.permits_local_copy(next_device.document(), second.key_id)
    source_again, _ = devices(PHONE)
    source_again._bound_inbox_uid = lambda: "u." + source_again.user_id
    old = compose_owner_receiver(source_again, lambda: verified_local_registry(source_again, 1))
    assert old.local_copy_permit(base.authority) is None

    active_second = cell(installed)
    cache = open_identity_cache(source_again.state_dir, source_again._cell_runtime.identity)
    try:
        cache.put(active_second, dirty=False)
    finally:
        cache.close()
    returning, _ = devices(PHONE)
    returning._bound_inbox_uid = lambda: "u." + returning.user_id
    third = compose_owner_receiver(returning, lambda: verified_local_registry(returning, 1))
    policy = ReceivingDevice(PHONE, 3, "work", "inbox")
    ready = third.offer(policy, expect_revision=active_second.revision)
    onward = reopened.release(policy, ready, expect_revision=active_second.revision)
    assert len(onward["handoff"]["origin"]["previous"]) == 1
    origin = dict(onward["handoff"]["origin"], previous=[])
    with pytest.raises(HandoffError):
        third.accept(dict(onward, handoff={**onward["handoff"], "origin": origin}))
    third.accept(onward)
    assert third.local_copy_permit(base.authority).selection == policy
    cache = open_identity_cache(returning.state_dir, returning._cell_runtime.identity)
    try:
        cache.put(replace(cell(returning), revision=active_second.revision), dirty=False)
    finally:
        cache.close()
    stale, _ = devices(PHONE)
    stale._bound_inbox_uid = lambda: "u." + stale.user_id
    rolled_back = compose_owner_receiver(stale, lambda: verified_local_registry(stale, 1))
    assert rolled_back.local_copy_permit(base.authority) is None
    rows = SqliteDeliveryRows(returning.state_dir / "user-receiver.sqlite3", HandoffJournal.tables)
    with rows.transaction() as tx:
        values = tx.get("receiving_origin", 1)
        tx.put("receiving_origin", 1, *values[:3], "[]")
    assert third.local_copy_permit(base.authority) is None


def test_fenced_release_cannot_be_reissued_to_a_replacement_key(tmp_path):
    from mobe.core.edge.adapters.storage.user_delivery.interface import SqliteDeliveryRows
    from mobe.core.runtime.ports.interface import HandoffError

    db = tmp_path / "old-source"
    def reopen():
        return HandoffJournal(SqliteDeliveryRows(db, HandoffJournal.tables), "user:u.test", "issuer", PHONE)

    source = ReceivingDevice(PHONE, 1, "work", "inbox").document()
    successor = ReceivingDevice(LAPTOP, 2, "work", "inbox").document()
    journal = reopen()
    journal.install(source, (), local_key_id="first")
    assert journal.release(source, successor, pairing_fingerprint="origin", successor_key_id="approved") == []
    with pytest.raises(HandoffError):
        reopen().release(source, successor, pairing_fingerprint="origin", successor_key_id="replacement")
    assert reopen().release(source, successor, pairing_fingerprint="origin", successor_key_id="approved") == []


def test_replacing_the_initial_signing_key_cannot_revive_a_selected_receiver(devices):
    from mobe.core.app.composition.cell_delivery.approval import verified_local_registry
    from mobe.core.app.composition.cell_delivery.owner import compose_owner_receiver
    from mobe.core.domain.cells.kinds.user.interface import DeviceEvent
    from mobe.core.domain.cells.kinds.user.user_key import crypto

    app, event = devices(PHONE)
    pairing = pair(app, event)
    selected = owner_receiver(app, "select", command(pairing))
    successor = DeviceEvent.sign(app._cell_runtime.identity, PHONE, 2, "active", *crypto.generate())
    local_device_state(app, {"event": successor.wire(), "loginGeneration": 1})
    restarted, _ = devices(PHONE)
    restarted._bound_inbox_uid = lambda: "u." + restarted.user_id
    service = compose_owner_receiver(restarted, lambda: verified_local_registry(restarted, 1))
    assert service.local_copy_permit(restarted._cell_runtime.identity.authority) is None
    with pytest.raises(DaemonRequestError):
        owner_receiver(restarted, "select", command(pairing))
    assert ReceivingDevice.from_cell(cell(restarted)).document() == selected["selection"]
