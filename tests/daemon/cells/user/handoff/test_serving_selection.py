"""An installed receiver resumes signed device service when the transport restarts."""

from types import SimpleNamespace

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.composition.cell_delivery.approval import local_device_state
from mobe.core.app.onboarding.lifecycle.user_cell import ensure_login_cell
from mobe.core.domain.cells.interface import open_identity_cache
from mobe.core.domain.cells.kinds.user.interface import DeviceEvent, DeviceRegistry
from mobe.core.domain.cells.kinds.user.user_key import crypto
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.identity import IdentityTransactionLock, read_identity_snapshot
from mobe.kernel import ipc_errors
from tests.daemon.cells.user.handoff.test_local_copy_admission import _select
from tests.support.user_cell.handoff_peer import A, B, IDENTITY


@pytest.fixture(autouse=True)
def persistent_cell_binding(monkeypatch):
    from tests.support.user_cell import handoff_peer

    monkeypatch.setattr(handoff_peer, "CellCache", lambda path: open_identity_cache(path.parent, IDENTITY))


def bind_local_approvals(peer):
    peer.listener.close()
    peer.listener = None
    app = peer.app
    fs = LocalOrgFs(author=IDENTITY.writer)
    app._require_orgfs_runtime = lambda: SimpleNamespace(facade=fs)
    with IdentityTransactionLock.acquire(app.mobe_home):
        ensure_login_cell(app.mobe_home, app.state_dir, read_identity_snapshot(app.mobe_home))
    local_device_state(app, {"event": peer.event.wire(), "loginGeneration": 1})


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
