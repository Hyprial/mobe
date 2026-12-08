"""A pinned device selects a real named route from the committed login cell."""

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
    fs = LocalOrgFs(author="user:alice")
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
            selected = owner_receiver(app, "select", command(origin))
            committed = ReceivingDevice.from_cell(peer.runtime.lookup(peer.service.cell_id))
            assert selected["selection"] == committed.document()
            delivered = DaemonApplication._submit_owner_device_copy(app, request)
            assert delivered.accepted and delivered.native_message_id == "posted-1"
            assert DaemonApplication._original_owner_device_copy(app, request).native_message_id == "posted-1"
            assert peer.gateway.count() == 1
        finally:
            app._owner_device_endpoint.close()
