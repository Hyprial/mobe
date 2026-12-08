"""An isolated logged-in device with the UC08 runtime, gateway and Zenoh transport."""

import json

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.identity import IdentityCredential, identity_credential_path, write_identity_credential
from tests.support.user_cell.handoff_peer import A, IDENTITY, SUB, Peer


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
