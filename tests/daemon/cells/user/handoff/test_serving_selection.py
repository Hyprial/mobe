"""Restore a signed receiver on the serving transport after a completed UC08 vote."""


import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.composition.cell_delivery.approval import local_device_state
from mobe.core.domain.cells.interface import open_identity_cache
from mobe.core.domain.cells.kinds.user.interface import DeviceEvent, DeviceRegistry
from mobe.core.domain.cells.kinds.user.user_key import crypto
from mobe.kernel import ipc_errors
from tests.daemon.cells.user.handoff.test_local_copy_admission import _select
from tests.support.user_cell.handoff_peer import A, B, IDENTITY
from tests.support.user_cell.serving import bind_local_approvals


@pytest.fixture(autouse=True)
def persistent_cell_binding(monkeypatch):
    from tests.support.user_cell import handoff_peer
    monkeypatch.setattr(handoff_peer, "CellCache", lambda path: open_identity_cache(path.parent, IDENTITY))


def test_serving_transport_uses_selected_receiver_and_original_receipts(peer):
    bind_local_approvals(peer)
    permit = _select(peer)
    app = peer.app
    DaemonApplication._start_owner_device_endpoint(app, peer.net, peer.keys)
    try:
        assert DaemonApplication._owner_copy_policy(app, IDENTITY.authority) == permit.selection
        request = peer.request("isolated-serving")
        result = DaemonApplication._submit_owner_device_copy(app, request)
        assert result.accepted and result.native_message_id == "posted-1"
        replay = DaemonApplication._submit_owner_device_copy(app, request)
        assert replay.duplicate and replay.native_message_id == result.native_message_id
        peer.gateway.lose_native_reply = True
        pending = peer.request("lost-reply")
        assert DaemonApplication._submit_owner_device_copy(app, pending).code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
        status = peer.service._key()
        revoked = DeviceEvent.sign(IDENTITY, A, 2, "revoked", *status)
        local_device_state(app, {"event": revoked.wire(), "loginGeneration": 1})
        assert DaemonApplication._owner_copy_policy(app, IDENTITY.authority) is None
        assert DaemonApplication._submit_owner_device_copy(app, pending).code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
        assert DaemonApplication._submit_owner_device_copy(app, request) == replay
        assert DaemonApplication._submit_owner_device_copy(app, peer.request("after-revocation")) is None
        assert peer.gateway.count() == 2
    finally:
        app._owner_device_endpoint.close()
    assert DaemonApplication._owner_copy_policy(app, IDENTITY.authority) is None


def test_owner_approval_alone_cannot_install_an_initial_receiver(peer):
    bind_local_approvals(peer)
    app = peer.app
    DaemonApplication._start_owner_device_endpoint(app, peer.net, peer.keys)
    try:
        assert DaemonApplication._owner_copy_policy(app, IDENTITY.authority) is None
        assert DaemonApplication._submit_owner_device_copy(app, peer.request("unselected")) is None
        assert peer.gateway.count() == 0
        assert peer.registry.state(A) == "active"
    finally:
        app._owner_device_endpoint.close()


def test_foreign_active_device_cannot_use_this_homes_confirmations(peer):
    bind_local_approvals(peer)
    _select(peer)
    app = peer.app
    other_key = crypto.generate()
    other = DeviceEvent.sign(IDENTITY, B, 1, "active", *other_key)
    local_device_state(app, {"event": other.wire(), "loginGeneration": 1})
    registry = DeviceRegistry(IDENTITY, (peer.event, other))
    cell = peer.runtime.update(peer.service.cell_id, members=registry.members(), expect_revision=2)
    DaemonApplication._start_owner_device_endpoint(app, peer.net, peer.keys)
    try:
        peer.sender.signing_identity = lambda _: (B, other_key)
        peer.sender.timeout = 0.4
        result = peer.sender.deliver(cell, registry, peer.request("signed-by-remote"))
        assert result.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
        assert peer.gateway.count() == 0
        assert DaemonApplication._submit_owner_device_copy(app, peer.request("signed-locally")).accepted
        assert peer.gateway.count() == 1
    finally:
        app._owner_device_endpoint.close()


def test_receiver_fenced_after_admission_returns_the_original_receipt(peer):
    bind_local_approvals(peer)
    permit = _select(peer)
    receiver = peer.service.receiver
    cell = peer.service._cell()
    request = peer.request("before-fence")
    first = receiver.deliver(cell, request, local_key_id=permit.key_id)
    assert first.accepted
    peer.service.journal.release(permit.selection.document(), {**permit.selection.document(), "epoch": 2})
    replay = receiver.deliver(cell, request, local_key_id=permit.key_id)
    assert replay.accepted and replay.duplicate and replay.native_message_id == first.native_message_id
    assert receiver.deliver(cell, peer.request("after-fence"), local_key_id=permit.key_id).definitely_not_sent
    assert peer.gateway.count() == 1


def test_serving_sender_queries_only_its_confirmed_device_for_a_transferred_receipt(peer):
    from mobe.core.domain.cells.kinds.user.interface import operation_identity
    from tests.support.user_cell.handoff_peer import policy

    bind_local_approvals(peer)
    _select(peer)
    app = peer.app
    DaemonApplication._start_owner_device_endpoint(app, peer.net, peer.keys)
    try:
        request = peer.request("old-device")
        sender = app._owner_device_endpoint.sender
        sender.session = peer.observed
        sender.timeout = 0.25
        sender.attempts.reserve(*operation_identity(request), policy(B, 1).document())
        result = DaemonApplication._submit_owner_device_copy(app, request)
        assert result.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
        assert peer.observed.actions == ["receipt"]
        assert peer.gateway.count() == 0
    finally:
        app._owner_device_endpoint.close()


def test_damaged_device_journal_keeps_the_daemon_available_for_local_queuing(peer):
    bind_local_approvals(peer)
    _select(peer)
    app = peer.app
    (app.state_dir / "user-receiver.sqlite3").write_bytes(b"damaged fixture db")
    DaemonApplication._start_owner_device_endpoint(app, peer.net, peer.keys)
    try:
        assert DaemonApplication._owner_copy_policy(app, IDENTITY.authority) is None
        assert DaemonApplication._submit_owner_device_copy(app, peer.request("unavailable")) is None
        assert peer.gateway.count() == 0
    finally:
        app._owner_device_endpoint.close()


def test_lookup_queries_original_only_and_cannot_admit_a_new_operation(peer):
    from dataclasses import replace
    from mobe.core.runtime.ports.interface import HandoffError
    from mobe.identity import identity_credential_path

    bind_local_approvals(peer)
    _select(peer)
    app = peer.app
    DaemonApplication._start_owner_device_endpoint(app, peer.net, peer.keys)
    try:
        def receipt(request):
            return DaemonApplication._original_owner_device_copy(app, request)

        request = peer.request("receipt-only")
        sender = app._owner_device_endpoint.sender
        sender.session = peer.observed
        assert receipt(request) is None
        assert peer.observed.actions == []
        peer.observed.drop_next_reply = True
        assert DaemonApplication._submit_owner_device_copy(app, request).code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
        original = receipt(request)
        assert original.accepted and original.native_message_id == "posted-1"
        assert receipt(request).duplicate
        with pytest.raises(HandoffError, match="conflict"):
            receipt(replace(request, message="changed"))
        assert receipt(replace(request, sender="other-sender")) is None
        assert peer.observed.actions == ["push", "receipt"] and peer.gateway.count() == 1
        identity_credential_path(mobe_home=app.mobe_home).unlink()
        assert receipt(request) is None
    finally:
        app._owner_device_endpoint.close()


def test_wire_uid_forwarding_requires_bound_selected_device_and_recovers_original(peer):
    from dataclasses import replace
    from mobe.core.app.application.messaging.inbox_surface.send_targets import user

    bind_local_approvals(peer)
    _select(peer)
    app = peer.app
    uid = app._bound_inbox_uid()
    request = replace(peer.request("external-origin"), owner=uid)
    app._owner_copy_policy = lambda target: DaemonApplication._owner_copy_policy(app, target)
    app._submit_owner_device_copy = lambda inner: DaemonApplication._submit_owner_device_copy(app, inner)
    app._original_owner_device_copy = lambda inner: DaemonApplication._original_owner_device_copy(app, inner)
    DaemonApplication._start_owner_device_endpoint(app, peer.net, peer.keys)
    try:
        assert user.accepts_owner_copy(app, uid)
        assert not user.accepts_owner_copy(app, app.owner)
        assert user.original_owner_copy(app, request) is None
        assert user.push_owner_copy(app, replace(request, owner=app.owner)) is None
        receipt = user.push_owner_copy(app, request)
        assert receipt.accepted and receipt.native_message_id == "posted-1"
        assert user.original_owner_copy(app, request).native_message_id == receipt.native_message_id
        assert user.original_owner_copy(app, replace(request, sender="other-origin")) is None
        assert peer.gateway.count() == 1
    finally:
        app._owner_device_endpoint.close()
