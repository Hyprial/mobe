"""Restore a signed receiver on the serving transport after a completed UC08 vote."""


from types import SimpleNamespace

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
        foreign_uid = "u.99999999-9999-4999-8999-999999999999"
        assert not user.accepts_owner_copy(app, app.owner)
        assert not user.accepts_owner_copy(app, foreign_uid)
        assert user.original_owner_copy(app, request) is None
        assert user.push_owner_copy(app, replace(request, owner=app.owner)) is None
        assert user.push_owner_copy(app, replace(request, owner=foreign_uid)) is None
        receipt = user.push_owner_copy(app, request)
        assert receipt.accepted and receipt.native_message_id == "posted-1"
        assert user.original_owner_copy(app, request).native_message_id == receipt.native_message_id
        assert user.original_owner_copy(app, replace(request, sender="other-origin")) is None
        assert peer.gateway.count() == 1
    finally:
        app._owner_device_endpoint.close()


def test_cold_same_subject_different_issuer_cannot_read_original_from_shared_state(peer, tmp_path):
    from tests.daemon.onboarding.wire.wire_support import commit_test_account
    from mobe.identity import read_device_record, write_device_record

    bind_local_approvals(peer)
    _select(peer)
    app = peer.app
    request = peer.request("issuer-scoped")
    DaemonApplication._start_owner_device_endpoint(app, peer.net, peer.keys)
    assert DaemonApplication._submit_owner_device_copy(app, request).accepted
    app._owner_device_endpoint.close()
    other = SimpleNamespace(**vars(app))
    other.mobe_home = tmp_path / "other-home"
    other.user_issuer = "https://another-issuer.example.test"
    commit_test_account(other.mobe_home, owner=app.owner, issuer=other.user_issuer, user_id=app.user_id)
    write_device_record(other.mobe_home, read_device_record(app.mobe_home))
    other._bound_inbox_uid = lambda: DaemonApplication._bound_inbox_uid(other)
    DaemonApplication._start_owner_device_endpoint(other, peer.net, peer.keys)
    try:
        assert DaemonApplication._original_owner_device_copy(other, request) is None
        assert peer.gateway.count() == 1
    finally:
        other._owner_device_endpoint.close()


def test_unscoped_history_needs_the_original_signed_receipt_before_reuse(peer):
    from dataclasses import asdict
    from mobe.core.app.composition.cell_delivery.peer import compose_outbound_attempts
    from mobe.core.domain.cells.kinds.user.interface import operation_identity
    from mobe.core.runtime.ports.interface import UserDeliveryResult

    bind_local_approvals(peer)
    permit = _select(peer)
    app = peer.app
    request = peer.request("legacy-receipt")
    identity = operation_identity(request)
    legacy = compose_outbound_attempts(app)
    legacy.reserve(*identity, permit.selection.document())
    legacy.settle(*identity, asdict(UserDeliveryResult(request.message_id, True, native_message_id="unverified")))
    DaemonApplication._start_owner_device_endpoint(app, peer.net, peer.keys)
    try:
        assert DaemonApplication._original_owner_device_copy(app, request) is None
        assert DaemonApplication._submit_owner_device_copy(app, request).code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
        assert peer.gateway.count() == 0
        service = app._owner_device_endpoint.current(request.owner)
        assert service.deliver_confirmed(request, permit.selection.document()).native_message_id == "posted-1"
        assert DaemonApplication._submit_owner_device_copy(app, request).native_message_id == "posted-1"
        assert DaemonApplication._original_owner_device_copy(app, request).native_message_id == "posted-1"
        assert peer.gateway.count() == 1
    finally:
        app._owner_device_endpoint.close()


@pytest.fixture
def restore(peer):
    app = peer.app

    def start():
        DaemonApplication._start_owner_device_endpoint(app, peer.net, peer.keys)
        return app._owner_device_endpoint.current(IDENTITY.authority)

    try:
        yield start
    finally:
        if endpoint := getattr(app, "_owner_device_endpoint", None):
            endpoint.close()


def test_selected_listener_restores_native_receipt_and_never_reposts(peer, restore):
    bind_local_approvals(peer)
    _select(peer)
    cell = peer.service._cell()
    request = peer.request("signed-restart")
    assert restore()
    peer.observed.drop_next_reply = True
    first = peer.sender.deliver(cell, peer.registry, request)
    assert first.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert peer.gateway.count() == 1
    assert restore()
    replay = peer.sender.deliver(cell, peer.registry, request)
    assert replay.accepted and replay.duplicate and replay.native_message_id == "posted-1"
    assert peer.observed.actions == ["push", "receipt"]
    assert peer.gateway.count() == 1


def test_approval_without_selection_installs_no_listener(peer, restore):
    bind_local_approvals(peer)
    assert restore() is None
    assert peer.app._owner_device_endpoint.listener is None
    assert peer.registry.state(A) == "active" and peer.gateway.count() == 0


def test_only_the_selected_home_can_use_its_confirmations(peer, restore):
    bind_local_approvals(peer)
    _select(peer)
    other_key = crypto.generate()
    other = DeviceEvent.sign(IDENTITY, B, 1, "active", *other_key)
    local_device_state(peer.app, {"event": other.wire(), "loginGeneration": 1})
    registry = DeviceRegistry(IDENTITY, (peer.event, other))
    cell = peer.runtime.update(peer.service.cell_id, members=registry.members(), expect_revision=2)
    assert restore()
    peer.sender.signing_identity = lambda _: (B, other_key)
    peer.sender.timeout = 0.3
    rejected = peer.sender.deliver(cell, registry, peer.request("foreign-signer"))
    assert rejected.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN and peer.gateway.count() == 0

def test_two_homes_with_only_a_local_vote_remain_silent_for_the_same_uid(tmp_path, monkeypatch):
    from tests.support.user_cell.serving import isolated_peer, select_receiver

    for directory, device in (("phone", A), ("laptop", B)):
        home = tmp_path / directory
        home.mkdir(mode=0o700)
        with isolated_peer(home, monkeypatch, device=device) as current:
            bind_local_approvals(current, confirm_pairing=False)
            select_receiver(current)
            app = current.app
            DaemonApplication._start_owner_device_endpoint(app, current.net, current.keys)
            try:
                assert app._owner_device_endpoint.current(IDENTITY.authority) is None
                assert app._owner_device_endpoint.listener is None
                assert DaemonApplication._submit_owner_device_copy(app, current.request("same-uid")) is None
                assert not current.gateway.count()
            finally:
                app._owner_device_endpoint.close()
