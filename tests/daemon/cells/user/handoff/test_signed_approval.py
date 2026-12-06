"""Exercise the daemon's receiving-device approval against its persisted OIDC identity."""

import pytest

from mobe.core.runtime.ports.interface import HandoffError
from tests.support.user_cell.handoff_peer import A, Peer, policy


def test_approval_uses_the_committed_oidc_subject(tmp_path, monkeypatch):
    monkeypatch.setenv("MOBE_HOME", str(tmp_path))
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
    peer = Peer(tmp_path, A, ["tcp/127.0.0.1:0"], [])
    try:
        peer.bind([peer.event.wire()])
        approval = peer.service.approve_initial(policy(A, 1), expect_revision=1)
        assert approval["device"] == A
        assert approval["keyId"] == peer.event.key_id
        peer.app.user_id = "another-subject"
        with pytest.raises(HandoffError, match="local signing identity mismatch"):
            peer.service.approve_initial(policy(A, 1), expect_revision=1)
    finally:
        peer.run({"action": "close"})
