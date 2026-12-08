"""The selected receiver owns local copy admission; the public sender remains a separate caller."""

import json
import multiprocessing
from dataclasses import replace

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.user_key.ipc import signer_for
from mobe.core.domain.cells.kinds.user.interface import DeviceEvent, DeviceRegistry, HandoffJournal
from mobe.core.domain.cells.kinds.user.user_key import crypto
from mobe.core.edge.adapters.storage.user_delivery.interface import SqliteDeliveryRows
from mobe.core.runtime.ports.interface import HandoffError
from mobe.identity import (
    IdentityCredential, identity_credential_path, read_device_record, write_device_record, write_identity_credential,
)
from tests.support.user_cell.handoff_peer import A, B, IDENTITY, SUB, Peer, policy


@pytest.fixture
def peer(tmp_path, monkeypatch):
    monkeypatch.setenv("MOBE_HOME", str(tmp_path))
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
    peer = Peer(tmp_path, A, ["tcp/127.0.0.1:0"], [])
    try:
        settings = tmp_path / "settings.json"
        data = json.loads(settings.read_text())
        data["homeAccount"] = {"issuer": IDENTITY.issuer, "userId": SUB, "owner": peer.app.owner}
        settings.write_text(json.dumps(data))
        write_identity_credential(IdentityCredential(1, IDENTITY.issuer, "fixture-only", "2026-01-01T00:00:00Z", 1),
                                  identity_credential_path(mobe_home=tmp_path))
        peer.app._bound_inbox_uid = lambda: DaemonApplication._bound_inbox_uid(peer.app)
        [gateway] = peer.app.load_persistent_configuration().channels.gateways
        gateway.app_id = "isolated-app"
        peer.bind([peer.event.wire()])
        yield peer
    finally:
        peer.run({"action": "close"})


def _select(peer):
    selected = policy(A, 1)
    service = peer.service
    vote = service.approve_initial(selected, expect_revision=1)
    service.select_initial(selected, {A: vote}, expect_revision=1)
    permit = service.local_copy_permit(IDENTITY.authority)
    assert permit is not None and permit.selection == selected
    return permit


@pytest.mark.parametrize("change", ["quarantined", "retired", "key-replaced", "device-replaced", "chat-replaced"])
def test_original_receiver_rechecks_authority_after_the_first_post(peer, change):
    service = peer.service
    assert service.local_copy_permit(IDENTITY.authority) is None
    permit = _select(peer)
    assert permit.route_snapshot == ("isolated-app", (("inbox", "fixture-private"),))
    operation, fingerprint = "local-copy:test", "same-content"
    calls = []

    def post(admitted):
        assert admitted()
        calls.append("text")
        if change in {"quarantined", "retired"}:
            store = signer_for(peer.app).store
            record = store.load_for_signing()
            with store.locked():
                store._write(replace(record, state=change, private_key=None))
        elif change == "key-replaced":
            successor = DeviceEvent.sign(IDENTITY, A, 2, "active", *crypto.generate())
            peer.registry = DeviceRegistry(IDENTITY, [peer.event, successor])
            assert peer.registry.state(A) == "active"
        elif change == "device-replaced":
            device = read_device_record(peer.root)
            write_device_record(peer.root, replace(device, device_uid=B.removeprefix("d.")))
        else:
            [gateway] = peer.app.load_persistent_configuration().channels.gateways
            gateway.routes[0].native_id = "another-chat"
        assert not admitted()
        return {"pushed": True, "pushCode": "TARGET_UNRESOLVED", "nativeMessageId": "first-text"}

    result = service.submit_local_copy(IDENTITY.authority, permit, operation, fingerprint, post)
    assert result == service.original_local_copy(IDENTITY.authority, permit.selection.document(), operation, fingerprint)
    assert result["nativeMessageId"] == "first-text" and calls == ["text"]
    assert not service.submit_local_copy(IDENTITY.authority, permit, operation, fingerprint, post)["pushed"]
    assert calls == ["text"]


def test_failed_receiver_replacement_closes_previous_admission(peer):
    service = peer.service
    permit = _select(peer)
    unbound = DeviceRegistry(replace(IDENTITY, home_bound=False), ())
    with pytest.raises(HandoffError, match="identity is unavailable"):
        DaemonApplication._user_device_delivery(peer.app, lambda: unbound)
    refused = service.submit_local_copy(IDENTITY.authority, permit, "local-copy:after-rebind", "test",
                                        lambda _: pytest.fail("old receiver still allowed a post"))
    assert refused == {"pushed": False, "pushCode": "TARGET_UNRESOLVED"}


def test_slow_receiver_installation_cannot_replace_a_later_one(peer):
    _select(peer)
    current = []

    def slow_registry():
        current.append(DaemonApplication._user_device_delivery(peer.app, lambda: peer.registry))
        return peer.registry

    with pytest.raises(HandoffError, match="superseded"):
        DaemonApplication._user_device_delivery(peer.app, slow_registry)
    [installed] = current
    assert installed.local_copy_permit(IDENTITY.authority) is not None
    assert peer.service.local_copy_permit(IDENTITY.authority) is None


def _race(path, selection, key_id, pipe):
    with pipe:
        journal = HandoffJournal(SqliteDeliveryRows(path, HandoffJournal.tables), IDENTITY.authority, IDENTITY.issuer, A)
        pipe.send("ready")
        assert pipe.poll(15) and pipe.recv() == "start"
        pipe.send(journal.admit(selection, "local-copy:race", "same-content", local_key_id=key_id))


def test_two_processes_cannot_both_admit_the_same_local_copy(peer):
    permit = _select(peer)
    ctx = multiprocessing.get_context("spawn")
    path = peer.root / "user-receiver.sqlite3"
    children = []
    try:
        for _ in range(2):
            parent, child = ctx.Pipe()
            worker = ctx.Process(target=_race, args=(path, permit.selection.document(), permit.key_id, child))
            children.append((worker, parent, child))
            worker.start()
            child.close()
        for _, pipe, _ in children:
            assert pipe.poll(15) and pipe.recv() == "ready"
        for _, pipe, _ in children:
            pipe.send("start")
        replies = []
        for worker, pipe, _ in children:
            assert pipe.poll(15)
            replies.append(pipe.recv())
            worker.join(timeout=10)
            assert worker.exitcode == 0
        assert sorted(replies) == [False, True]
    finally:
        for worker, parent, child in children:
            parent.close()
            child.close()
            if worker.is_alive():
                worker.terminate()
                worker.join(timeout=10)
            worker.close()
    journal = peer.service.journal
    assert journal.receipt("local-copy:race", "same-content") is None
    journal.settle("local-copy:race", "same-content", {"pushed": True})
    assert journal.receipt("local-copy:race", "same-content") == {"pushed": True}
