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


def test_first_choice_survives_cell_revision_race(tmp_path, monkeypatch):
    from mobe.core.domain.cells.model import CellError

    monkeypatch.setenv("MOBE_HOME", str(tmp_path))
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
    peer = Peer(tmp_path, A, ["tcp/127.0.0.1:0"], [])
    try:
        peer.bind([peer.event.wire()])
        first = policy(A, 1)
        approve = peer.service.approve_initial
        select = peer.service.select_initial
        vote = approve(first, expect_revision=1)
        update = peer.runtime.update

        def concurrent_update(cell_id, **kwargs):
            update(cell_id, name="renamed", expect_revision=1)
            return update(cell_id, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(peer.runtime, "update", concurrent_update)
            with pytest.raises(CellError, match="revision"):
                select(first, {A: vote}, expect_revision=1)
        vote = approve(first, expect_revision=2)
        committed = select(first, {A: vote}, expect_revision=2)
        assert committed.params["user.delivery"] == first.document()
        assert peer.service.deliver(peer.request("after-cas")).accepted
    finally:
        peer.run({"action": "close"})


def test_push_and_receipt_require_a_scoped_device_signature(tmp_path, monkeypatch):
    from mobe.core.app.composition.cell_delivery.peer import (
        _request_header,
        _verify_request,
    )
    from mobe.core.domain.cells.kinds.user.interface import sign_device_proof

    monkeypatch.setenv("MOBE_HOME", str(tmp_path))
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
    peer = Peer(tmp_path, A, ["tcp/127.0.0.1:0"], [])
    try:
        peer.bind([peer.event.wire()])
        cell = peer.service._cell()
        destination = policy(A, 1).document()
        request = peer.request("signed-operation")
        for action in ("push", "receipt"):
            header = _request_header(cell, action, destination, destination, request)
            proof = sign_device_proof(peer.registry, A, peer.service._key(), header)
            frame = {
                "action": action,
                "destination": destination,
                "original": destination,
                "proof": proof,
            }
            _verify_request(cell, peer.registry, A, frame, request)
            with pytest.raises(HandoffError):
                _verify_request(cell, peer.registry, A, frame, peer.request("other"))
            with pytest.raises(HandoffError):
                _verify_request(
                    cell, peer.registry, A, {**frame, "action": "other"}, request
                )
    finally:
        peer.run({"action": "close"})
