"""An isolated logged-in device with the UC08 runtime, gateway and Zenoh transport."""

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
from contextlib import contextmanager
import json
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cell_delivery.approval import local_device_state, owner_pairing
from mobe.core.app.onboarding.lifecycle.user_cell import ensure_login_cell
from mobe.core.domain.cells.interface import open_identity_cache
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.identity import IdentityTransactionLock, read_identity_snapshot

from mobe.core.app.application import DaemonApplication
from mobe.identity import IdentityCredential, identity_credential_path, write_identity_credential
from tests.support.user_cell.handoff_peer import A, IDENTITY, SUB, Peer, policy


@contextmanager
def isolated_peer(tmp_path, monkeypatch, *, device=A):
    monkeypatch.setenv("MOBE_HOME", str(tmp_path))
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
    peer = Peer(tmp_path, device, ["tcp/127.0.0.1:0"], [])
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


def bind_local_approvals(peer, *, confirm_pairing=True):
    peer.listener.close()
    peer.listener = None
    app = peer.app
    fs = LocalOrgFs(author=IDENTITY.writer, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    app._require_orgfs_runtime = lambda: SimpleNamespace(facade=fs)
    with IdentityTransactionLock.acquire(app.mobe_home):
        ensure_login_cell(app.mobe_home, app.state_dir, read_identity_snapshot(app.mobe_home))
    local_device_state(app, {"event": peer.event.wire(), "loginGeneration": 1})
    if not confirm_pairing:
        return
    proposal = owner_pairing(app, "propose", {"device": peer.event.device, "keyId": peer.event.key_id, "loginGeneration": 1})
    owner_pairing(app, "confirm", {**proposal, "loginGeneration": 1})


def select_receiver(peer):
    selected = policy(peer.service.device, 1)
    service = peer.service
    vote = service.approve_initial(selected, expect_revision=1)
    service.select_initial(selected, {service.device: vote}, expect_revision=1)
    permit = service.local_copy_permit(IDENTITY.authority)
    assert permit is not None and permit.selection == selected
    return permit


@pytest.fixture
def peer(tmp_path, monkeypatch):
    with isolated_peer(tmp_path, monkeypatch) as current:
        yield current


@pytest.fixture
def selected_peer(tmp_path, monkeypatch):
    from tests.support.user_cell import handoff_peer

    monkeypatch.setattr(handoff_peer, "CellCache", lambda path: open_identity_cache(path.parent, IDENTITY))
    with isolated_peer(tmp_path, monkeypatch) as current:
        bind_local_approvals(current)
        select_receiver(current)
        app = current.app
        app._owner_copy_policy = lambda target: DaemonApplication._owner_copy_policy(app, target)
        app._submit_owner_device_copy = lambda request: DaemonApplication._submit_owner_device_copy(app, request)
        app._original_owner_device_copy = lambda request: DaemonApplication._original_owner_device_copy(app, request)
        DaemonApplication._start_owner_device_endpoint(app, current.net, current.keys)
        try:
            yield current
        finally:
            app._owner_device_endpoint.close()
